"""Exporta el resultado del pipeline a CSV listos para Power BI (modelo estrella).

    python -m edualerta.export_powerbi                 # escribe junto a la base SQLite, en powerbi/
    python -m edualerta.export_powerbi --out <carpeta>

El pipeline también lo ejecuta como último paso, así que cada corrida (manual o del ejecutor
periódico) deja los CSV al día. En Docker quedan en /app/data/db/powerbi; para copiarlos al equipo:

    docker compose cp app:/app/data/db/powerbi powerbi/datos

Qué genera
----------
Dimensiones
    dim_periodo.csv        trimestres con datos (orden cronológico)
    dim_region.csv         regiones educativas del escenario
    dim_centro.csv         centros con región, zona y nivel (premedia / media)
    dim_estudiante.csv     estudiante anónimo (código, género, año de nacimiento)
Hechos
    hechos_estudiante.csv  una fila por estudiante y trimestre: las 3 señales, el nivel de alerta,
                           los motivos y el nivel del trimestre anterior (para ver la alerta temprana)
    hechos_centro.csv      una fila por centro y trimestre: alertas, tecnología, grupo k-means
                           y tipo de apoyo sugerido
    seguimiento.csv        expedientes de seguimiento (vienen de MongoDB)
Calidad de datos (la limpieza que hace el pipeline, en números)
    calidad_archivos.csv     registros leídos / aceptados / rechazados por archivo
    calidad_rechazos.csv     cada registro rechazado con su motivo y dimensión de calidad
    calidad_correcciones.csv valores que el pipeline corrigió (no rechazó) por regla
    calidad_columnas.csv     encabezado original de cada archivo -> nombre estándar
    calidad_ejecuciones.csv  bitácora de corridas del pipeline

Los datos son sintéticos: el script solo da forma al resultado del pipeline, no inventa cifras.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from edualerta import config
from edualerta.db import mongo, sql
from edualerta.etl import extract, transform
from edualerta.services import segmentation, tech

NIVEL_ORDEN = {"prioritario": 1, "preventivo": 2, "regular": 3}


# --------------------------------------------------------------------------- utilidades
def _write(df: pd.DataFrame, out: Path, name: str) -> int:
    # utf-8 con BOM: Power BI y Excel reconocen tildes y la ñ sin configurar nada
    df.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    return len(df)


def _periodos_con_datos(conn) -> list[str]:
    return sql.periods(conn)


# --------------------------------------------------------------------------- dimensiones
def dim_periodo(conn) -> pd.DataFrame:
    df = sql.query_df(conn, "SELECT codigo AS periodo_codigo, anio, trimestre, fecha_inicio, fecha_fin "
                            "FROM periodos ORDER BY anio, trimestre")
    df = df[df["periodo_codigo"].isin(_periodos_con_datos(conn))].reset_index(drop=True)
    df["orden"] = range(1, len(df) + 1)
    df["etiqueta"] = df["anio"].astype(str) + " · T" + df["trimestre"].astype(str)
    return df


def dim_region(conn) -> pd.DataFrame:
    df = sql.query_df(conn, "SELECT codigo AS region_codigo, nombre AS region_nombre, tipo AS region_tipo "
                            "FROM regiones ORDER BY codigo")
    # punto central de cada región (sirve para un mapa de burbujas; la geometría es aproximada)
    geo = config.sqlite_path().parent / "regiones_procesadas.geojson"
    if geo.exists():
        pts = {}
        for f in json.loads(geo.read_text("utf-8"))["features"]:
            ring = f["geometry"]["coordinates"][0]
            pts[f["properties"]["codigo"]] = (sum(p[1] for p in ring) / len(ring), sum(p[0] for p in ring) / len(ring))
        df["latitud"] = df["region_codigo"].map(lambda c: round(pts[c][0], 4) if c in pts else None)
        df["longitud"] = df["region_codigo"].map(lambda c: round(pts[c][1], 4) if c in pts else None)
    return df


def dim_centro(conn) -> pd.DataFrame:
    return sql.query_df(conn, """SELECT codigo AS centro_codigo, nombre AS centro_nombre, region_codigo, zona,
                                        dependencia, nivel AS nivel_educativo FROM centros ORDER BY codigo""")


def dim_estudiante(conn) -> pd.DataFrame:
    return sql.query_df(conn, "SELECT codigo AS estudiante_codigo, genero, anio_nacimiento FROM estudiantes "
                              "ORDER BY codigo")


# --------------------------------------------------------------------------- hechos
def hechos_estudiante(conn) -> pd.DataFrame:
    df = sql.query_df(conn, """
        SELECT i.estudiante_codigo, i.periodo_codigo, i.centro_codigo, i.grado,
               i.dias_programados, i.dias_asistidos, i.ausencias_injustificadas, i.ausencias_justificadas,
               i.asistencia_pct, i.max_ausencias_consecutivas, i.promedio, i.asignaturas_reprobadas,
               i.aprobado, i.nivel_alerta, i.motivos, p.anio, p.trimestre
        FROM indicadores i JOIN periodos p ON p.codigo = i.periodo_codigo""")
    df = df.sort_values(["estudiante_codigo", "anio", "trimestre"]).reset_index(drop=True)
    df["nivel_orden"] = df["nivel_alerta"].map(NIVEL_ORDEN)
    df["es_prioritario"] = (df["nivel_alerta"] == "prioritario").astype(int)
    df["es_preventivo"] = (df["nivel_alerta"] == "preventivo").astype(int)
    df["en_alerta"] = (df["nivel_alerta"] != "regular").astype(int)

    motivos = df["motivos"].map(json.loads)
    for crit, col in (("asistencia", "motivo_asistencia"), ("promedio", "motivo_promedio"),
                      ("ausencias_consecutivas", "motivo_ausencias_seguidas")):
        df[col] = motivos.map(lambda ms, c=crit: int(any(m["criterio"] == c for m in ms)))
    df["motivos_texto"] = motivos.map(lambda ms: " · ".join(m["texto"] for m in ms) or "Sin criterios de alerta")
    df["num_motivos"] = motivos.map(len)

    # trayectoria: nivel del trimestre anterior del mismo estudiante
    prev = df.groupby("estudiante_codigo")["nivel_alerta"].shift(1)
    df["nivel_anterior"] = prev.fillna("sin dato")
    order_prev = prev.map(NIVEL_ORDEN)
    df["tendencia"] = "sin dato"
    df.loc[order_prev.notna() & (df["nivel_orden"] < order_prev), "tendencia"] = "empeora"
    df.loc[order_prev.notna() & (df["nivel_orden"] > order_prev), "tendencia"] = "mejora"
    df.loc[order_prev.notna() & (df["nivel_orden"] == order_prev), "tendencia"] = "igual"
    # alerta temprana: llega a prioritario y el trimestre anterior ya estaba en preventivo
    df["avisado_antes"] = ((df["nivel_alerta"] == "prioritario") & (prev == "preventivo")).astype(int)

    df["clave"] = df["estudiante_codigo"] + "|" + df["periodo_codigo"]
    cols = ["clave", "estudiante_codigo", "periodo_codigo", "centro_codigo", "grado", "dias_programados",
            "dias_asistidos", "ausencias_injustificadas", "ausencias_justificadas", "asistencia_pct",
            "max_ausencias_consecutivas", "promedio", "asignaturas_reprobadas", "aprobado", "nivel_alerta",
            "nivel_orden", "es_prioritario", "es_preventivo", "en_alerta", "motivo_asistencia", "motivo_promedio",
            "motivo_ausencias_seguidas", "num_motivos", "motivos_texto", "nivel_anterior", "tendencia",
            "avisado_antes"]
    return df[cols]


def _tipo_apoyo(row, umbral_pct: float) -> str:
    academico = row["pct_prioritarios"] >= umbral_pct
    tecnologico = row["necesidad_tecnologica"] == "alta"
    if academico and tecnologico:
        return "Tutoría + tecnología"
    if academico:
        return "Tutoría académica"
    if tecnologico:
        return "Equipos y conectividad"
    return "Monitoreo regular"


def hechos_centro(conn, rules: dict) -> pd.DataFrame:
    ind = sql.query_df(conn, """
        SELECT centro_codigo, periodo_codigo, COUNT(*) AS estudiantes,
               SUM(dias_asistidos) AS dias_asistidos, SUM(dias_programados) AS dias_programados,
               AVG(promedio) AS promedio,
               SUM(nivel_alerta='prioritario') AS prioritarios, SUM(nivel_alerta='preventivo') AS preventivos,
               SUM(COALESCE(aprobado,0)) AS aprobados, SUM(aprobado IS NOT NULL) AS evaluados
        FROM indicadores GROUP BY centro_codigo, periodo_codigo""")
    ind["asistencia_pct"] = (ind["dias_asistidos"] / ind["dias_programados"] * 100).round(1)
    ind["promedio"] = ind["promedio"].round(1)
    ind["pct_prioritarios"] = (ind["prioritarios"] / ind["estudiantes"] * 100).round(1)

    frames = []
    for per in _periodos_con_datos(conn):
        res = tech.resources_frame(conn, per, rules)
        if res.empty:
            continue
        res = res[["centro_codigo", "periodo_codigo", "tiene_internet", "velocidad_mbps", "dispositivos",
                   "dispositivos_por_estudiante", "necesidad", "motivos"]].rename(
            columns={"necesidad": "necesidad_tecnologica", "motivos": "motivo_tecnologico"})
        feats = segmentation.center_features(conn, per, rules)
        if len(feats) >= 3:
            seg = segmentation.segment(feats)
            names = {g["grupo"]: g["perfil"] for g in seg["grupos"]}
            km = seg["centros"][["centro_codigo", "grupo"]].copy()
            km["grupo_kmeans"] = km["grupo"].map(names)
            km["silueta_kmeans"] = seg["silueta"]
            res = res.merge(km.drop(columns="grupo"), on="centro_codigo", how="left")
        frames.append(res)
    tec = pd.concat(frames, ignore_index=True)

    df = ind.merge(tec, on=["centro_codigo", "periodo_codigo"], how="left")
    umbral = rules["recomendaciones"]["pct_prioritarios_centro"]
    df["tipo_apoyo"] = df.apply(_tipo_apoyo, axis=1, umbral_pct=umbral)
    df["clave"] = df["centro_codigo"] + "|" + df["periodo_codigo"]
    cols = ["clave", "centro_codigo", "periodo_codigo", "estudiantes", "dias_asistidos", "dias_programados",
            "asistencia_pct", "promedio", "aprobados", "evaluados", "prioritarios", "preventivos",
            "pct_prioritarios", "tiene_internet", "velocidad_mbps", "dispositivos", "dispositivos_por_estudiante",
            "necesidad_tecnologica", "motivo_tecnologico", "grupo_kmeans", "silueta_kmeans", "tipo_apoyo"]
    return df[cols].sort_values(["periodo_codigo", "centro_codigo"]).reset_index(drop=True)


def seguimiento() -> pd.DataFrame:
    cols = ["id", "estudiante_codigo", "fecha", "tipo", "texto", "autor_rol"]
    try:
        docs = list(mongo.require().observaciones.find({}, {"estudiante_codigo": 1, "fecha": 1, "tipo": 1,
                                                            "texto": 1, "autor_rol": 1}))
    except mongo.MongoUnavailable:
        print("Aviso: MongoDB no disponible; seguimiento.csv queda vacío.")
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(docs).rename(columns={"_id": "id"})
    return df.reindex(columns=cols).sort_values(["estudiante_codigo", "fecha"]).reset_index(drop=True)


# --------------------------------------------------------------------------- calidad de datos
DIMENSIONES = [  # (texto en el motivo, dimensión de calidad)
    ("vacío", "Completitud"), ("vacio", "Completitud"),
    ("duplicado", "Unicidad"), ("repetida", "Unicidad"),
    ("no registrado", "Integridad referencial"), ("inexistente", "Integridad referencial"),
    ("sin matrícula", "Integridad referencial"),
    ("fuera", "Validez (rango)"), ("no pertenece", "Validez (rango)"), ("no corresponde", "Validez (rango)"),
    ("no numérica", "Formato"), ("inválid", "Formato"), ("no reconocido", "Formato"), ("formato", "Formato"),
    ("no válid", "Formato"),
]


def _dimension(motivo: str) -> str:
    m = motivo.lower()
    for texto, dim in DIMENSIONES:
        if texto in m:
            return dim
    return "Otra"


def _fuentes_meta() -> pd.DataFrame:
    return pd.DataFrame([{"fuente": s["nombre"], "formato": s["formato"].upper(), "entidad": s["entidad"],
                          "responsable": s["responsable"], "descripcion": s["descripcion"]}
                         for s in config.sources()])


def calidad_archivos(conn) -> pd.DataFrame:
    df = sql.query_df(conn, """SELECT fuente, archivo, registros AS leidos, aceptados, rechazados,
                                      ejecucion_id, procesado_en FROM archivos_procesados""")
    df = df.merge(_fuentes_meta(), on="fuente", how="left")
    df["pct_aceptado"] = (df["aceptados"] / df["leidos"].where(df["leidos"] > 0) * 100).round(2)
    return df.sort_values(["ejecucion_id", "fuente"]).reset_index(drop=True)


def _registro_original(fuente: str, archivo: str, fila) -> str | None:
    """Fila tal como llegó en el archivo crudo (antes de limpiar), para mostrar el dato con el error."""
    src = next((s for s in config.sources() if s["nombre"] == fuente), None)
    if src is None or pd.isna(fila):
        return None
    path = next((p for p in extract.discover(src) if p.name == archivo), None)
    if path is None:
        return None
    raw = _RAW_CACHE.setdefault(str(path), extract.read_source(path, src["formato"]))
    i = int(fila) - 2  # la fila 1 del archivo es el encabezado
    if not 0 <= i < len(raw):
        return None
    rec = raw.iloc[i]
    return " | ".join(f"{k}={'' if pd.isna(v) else v}" for k, v in rec.items() if not str(k).startswith("_"))


_RAW_CACHE: dict[str, pd.DataFrame] = {}


def calidad_rechazos(conn) -> pd.DataFrame:
    df = sql.query_df(conn, "SELECT id, ejecucion_id, fuente, archivo, fila, motivo FROM rechazos_etl")
    df["dimension_calidad"] = df["motivo"].map(_dimension)
    df["registro_original"] = [_registro_original(f, a, n) for f, a, n in
                               zip(df["fuente"], df["archivo"], df["fila"])]
    return df.merge(_fuentes_meta()[["fuente", "formato"]], on="fuente", how="left")


def _correcciones_fuente(source: dict) -> list[dict]:
    """Cuenta los valores que el pipeline corrige (no rechaza) comparando el archivo crudo con la regla."""
    reglas = {
        "centros": [("codigo", "Código de centro llevado a CE-NNN", transform.norm_center),
                    ("zona", "Texto llevado a minúsculas", lambda s: s.str.lower())],
        "estudiantes": [("codigo", "Código de estudiante llevado a E-NNNN", transform.norm_student),
                        ("genero", "Género unificado a F / M", lambda s: transform._lower_map(s, transform.GENERO_MAP))],
        "matriculas": [("estudiante_codigo", "Código de estudiante llevado a E-NNNN", transform.norm_student),
                       ("centro_codigo", "Código de centro llevado a CE-NNN", transform.norm_center)],
        "asistencias": [("estudiante_codigo", "Código de estudiante llevado a E-NNNN", transform.norm_student),
                        ("fecha", "Fecha dd/mm/aaaa convertida a aaaa-mm-dd",
                         lambda s: transform.parse_dates(s).dt.strftime("%Y-%m-%d")),
                        ("estado", "Estado abreviado (P, A, J, T…) traducido",
                         lambda s: transform._lower_map(s, transform.ESTADOS_ASISTENCIA))],
        "calificaciones": [("estudiante_codigo", "Código de estudiante llevado a E-NNNN", transform.norm_student),
                           ("nota", "Coma decimal convertida a punto",
                            lambda s: s.where(~s.astype("string").str.contains(",", na=False),
                                              s.astype("string").str.replace(",", ".", regex=False)))],
        "recursos_tecnologicos": [("centro_codigo", "Código de centro llevado a CE-NNN", transform.norm_center)],
    }.get(source["entidad"], [])
    out = []
    for path in extract.discover(source):
        try:
            raw = extract.normalize_columns(extract.read_source(path, source["formato"]), source.get("alias"))
        except extract.SourceError:
            continue
        espacios = 0
        for col in raw.columns:
            if col.startswith("_"):
                continue
            s = raw[col].dropna().astype(str)
            espacios += int((s != s.str.strip()).sum())
        if espacios:
            out.append({"fuente": source["nombre"], "archivo": path.name, "regla": "Espacios sobrantes eliminados",
                        "columna": "(todas)", "valores_corregidos": espacios})
        for col, regla, fn in reglas:
            if col not in raw.columns:
                continue
            s = raw[col].where(raw[col].isna(), raw[col].astype(str).str.strip())
            fixed = fn(s)
            changed = fixed.notna() & s.notna() & (fixed.astype(str) != s.astype(str))
            if changed.any():
                out.append({"fuente": source["nombre"], "archivo": path.name, "regla": regla, "columna": col,
                            "valores_corregidos": int(changed.sum())})
    return out


def calidad_correcciones() -> pd.DataFrame:
    rows = []
    for s in config.sources():
        rows += _correcciones_fuente(s)
    df = pd.DataFrame(rows, columns=["fuente", "archivo", "regla", "columna", "valores_corregidos"])
    return df.merge(_fuentes_meta()[["fuente", "formato"]], on="fuente", how="left")


def calidad_columnas() -> pd.DataFrame:
    rows = []
    for s in config.sources():
        alias = {extract.normalize_name(k): v for k, v in (s.get("alias") or {}).items()}
        for path in extract.discover(s):
            try:
                raw = extract.read_source(path, s["formato"])
            except extract.SourceError:
                continue
            for col in raw.columns:
                if str(col).startswith("_"):
                    continue
                norm = alias.get(extract.normalize_name(col), extract.normalize_name(col))
                rows.append({"fuente": s["nombre"], "archivo": path.name, "columna_original": col,
                             "columna_estandar": norm, "renombrada": int(str(col) != norm)})
    return pd.DataFrame(rows)


def calidad_ejecuciones(conn) -> pd.DataFrame:
    return sql.query_df(conn, """SELECT id AS ejecucion_id, inicio, fin, estado, disparador, leidos, aceptados,
                                        rechazados, omitidos FROM ejecuciones_etl ORDER BY id""")


# --------------------------------------------------------------------------- principal
def export(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    with sql.session() as conn:
        rules = sql.get_rules(conn)
        counts["dim_periodo"] = _write(dim_periodo(conn), out, "dim_periodo")
        counts["dim_region"] = _write(dim_region(conn), out, "dim_region")
        counts["dim_centro"] = _write(dim_centro(conn), out, "dim_centro")
        counts["dim_estudiante"] = _write(dim_estudiante(conn), out, "dim_estudiante")
        counts["hechos_estudiante"] = _write(hechos_estudiante(conn), out, "hechos_estudiante")
        counts["hechos_centro"] = _write(hechos_centro(conn, rules), out, "hechos_centro")
        counts["calidad_archivos"] = _write(calidad_archivos(conn), out, "calidad_archivos")
        counts["calidad_rechazos"] = _write(calidad_rechazos(conn), out, "calidad_rechazos")
        counts["calidad_ejecuciones"] = _write(calidad_ejecuciones(conn), out, "calidad_ejecuciones")
    counts["calidad_correcciones"] = _write(calidad_correcciones(), out, "calidad_correcciones")
    counts["calidad_columnas"] = _write(calidad_columnas(), out, "calidad_columnas")
    counts["seguimiento"] = _write(seguimiento(), out, "seguimiento")
    return counts


def default_out() -> Path:
    """Junto a la base SQLite: en Docker es /app/data/db/powerbi (volumen persistente)."""
    return config.sqlite_path().parent / "powerbi"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edualerta.export_powerbi")
    parser.add_argument("--out", default=str(default_out()), help="carpeta de salida")
    args = parser.parse_args(argv)
    counts = export(Path(args.out))
    print(f"CSV para Power BI escritos en {args.out}")
    for name, n in counts.items():
        print(f"  {name + '.csv':28s} {n:>7,} filas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
