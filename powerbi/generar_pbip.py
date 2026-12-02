# Genera el proyecto Power BI (PBIP: model.bim + report.json) a partir de los CSV de powerbi/datos.
import csv, json, os, sys, uuid, shutil

ROOT = sys.argv[1]                      # carpeta powerbi/ del repo
DATA = os.path.join(ROOT, "datos")
NAME = "EDU-ALERTA"
SM = os.path.join(ROOT, f"{NAME}.SemanticModel")
RP = os.path.join(ROOT, f"{NAME}.Report")

TABLES = ["dim_periodo", "dim_region", "dim_centro", "dim_estudiante", "hechos_estudiante", "hechos_centro",
          "calidad_archivos", "calidad_rechazos", "calidad_correcciones", "calidad_columnas",
          "calidad_ejecuciones", "seguimiento"]
DATE_COLS = {"fecha_inicio", "fecha_fin", "inicio", "fin", "procesado_en", "fecha"}
TEXT_COLS = {"trimestre_txt"}

def infer(rows, col):
    if col in DATE_COLS:
        return "dateTime"
    vals = [r[col] for r in rows if r[col] != ""]
    if not vals:
        return "string"
    try:
        [int(v) for v in vals]; return "int64"
    except ValueError:
        pass
    try:
        [float(v) for v in vals]; return "double"
    except ValueError:
        return "string"

M_TYPE = {"int64": "Int64.Type", "double": "type number", "string": "type text", "dateTime": "type datetime"}

tables = []
for t in TABLES:
    with open(os.path.join(DATA, t + ".csv"), encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        cols = list(rows[0].keys())
    types = {c: infer(rows, c) for c in cols}
    m = ["let",
         f'    Origen = Csv.Document(File.Contents(CarpetaDatos & "{t}.csv"), [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
         "    Encabezados = Table.PromoteHeaders(Origen, [PromoteAllScalars=true]),",
         "    Tipos = Table.TransformColumnTypes(Encabezados, {" +
         ", ".join('{"%s", %s}' % (c, M_TYPE[types[c]]) for c in cols) + '}, "en-US")',
         "in", "    Tipos"]
    columns = []
    for c in cols:
        col = {"name": c, "dataType": types[c], "sourceColumn": c, "summarizeBy": "none"}
        if types[c] == "dateTime":
            col["formatString"] = "dd/mm/yyyy hh:nn" if c in {"inicio", "fin", "procesado_en"} else "dd/mm/yyyy"
        if types[c] == "double":
            col["formatString"] = "0.0" if c not in {"dispositivos_por_estudiante", "latitud", "longitud", "silueta_kmeans"} else "0.00"
        columns.append(col)
    tables.append({"name": t, "columns": columns,
                   "partitions": [{"name": t, "mode": "import", "source": {"type": "m", "expression": m}}]})

def col(t, c):
    for tb in tables:
        if tb["name"] == t:
            for cc in tb["columns"]:
                if cc["name"] == c:
                    return cc
    raise KeyError((t, c))

col("dim_periodo", "etiqueta")["sortByColumn"] = "orden"
col("hechos_estudiante", "nivel_alerta")["sortByColumn"] = "nivel_orden"
for t, c in [("dim_periodo", "orden"), ("hechos_estudiante", "nivel_orden"), ("hechos_estudiante", "clave"),
             ("hechos_centro", "clave")]:
    col(t, c)["isHidden"] = True

N0, P1, D2 = "#,0", "0.0 %;-0.0 %;0.0 %", "0.00"
MEASURES = [
    # Página 1: calidad
    ("Registros leídos", "SUM ( calidad_archivos[leidos] )", N0),
    ("Registros aceptados", "SUM ( calidad_archivos[aceptados] )", N0),
    ("Registros rechazados", "SUM ( calidad_archivos[rechazados] )", N0),
    ("% aceptado", "DIVIDE ( [Registros aceptados], [Registros leídos] )", "0.00 %;-0.00 %;0.00 %"),
    ("Valores corregidos", "SUM ( calidad_correcciones[valores_corregidos] )", N0),
    ("Encabezados unificados", "CALCULATE ( COUNTROWS ( calidad_columnas ), calidad_columnas[renombrada] = 1 )", N0),
    ("Fuentes cargadas", "DISTINCTCOUNT ( calidad_archivos[fuente] )", N0),
    ("Rechazos", "COUNTROWS ( calidad_rechazos )", N0),
    ("Estado de los datos", 'IF ( [% aceptado] >= 0.99 && [Fuentes cargadas] = 9, "Apto para decidir", "Revisar antes de decidir" )', None),
    ("Color estado", 'IF ( [Estado de los datos] = "Apto para decidir", "#C8E6A0", "#FFB4A2" )', None),
    ("Última carga", "MAX ( calidad_ejecuciones[fin] )", "dd/mm/yyyy hh:nn"),
    # Página 2: prioridad
    ("Estudiantes", "COUNTROWS ( hechos_estudiante )", N0),
    ("Prioritarios", "SUM ( hechos_estudiante[es_prioritario] )", N0),
    ("Preventivos", "SUM ( hechos_estudiante[es_preventivo] )", N0),
    ("Tasa de asistencia", "DIVIDE ( SUM ( hechos_estudiante[dias_asistidos] ), SUM ( hechos_estudiante[dias_programados] ) )", P1),
    ("Tasa de aprobación", "DIVIDE ( SUM ( hechos_estudiante[aprobado] ), COUNT ( hechos_estudiante[aprobado] ) )", P1),
    ("Prioritarios con señal previa", 'CALCULATE ( [Prioritarios], hechos_estudiante[nivel_anterior] IN { "preventivo", "prioritario" } )', N0),
    ("% con señal previa", "DIVIDE ( [Prioritarios con señal previa], [Prioritarios] )", P1),
    ("Motivo: asistencia", "CALCULATE ( [Prioritarios], hechos_estudiante[motivo_asistencia] = 1 )", N0),
    ("Motivo: ausencias seguidas", "CALCULATE ( [Prioritarios], hechos_estudiante[motivo_ausencias_seguidas] = 1 )", N0),
    ("Motivo: promedio", "CALCULATE ( [Prioritarios], hechos_estudiante[motivo_promedio] = 1 )", N0),
    ("Color nivel", 'SWITCH ( SELECTEDVALUE ( hechos_estudiante[nivel_alerta] ), "prioritario", "#F2C9BD", "preventivo", "#F6E3B4", "#FFFFFF" )', None),
    # Página 3: apoyo
    ("Centros", "DISTINCTCOUNT ( hechos_centro[centro_codigo] )", N0),
    ("Estudiantes del centro", "SUM ( hechos_centro[estudiantes] )", N0),
    ("% prioritarios", "DIVIDE ( SUM ( hechos_centro[prioritarios] ), SUM ( hechos_centro[estudiantes] ) )", P1),
    ("Conectividad", "AVERAGE ( hechos_centro[tiene_internet] )", P1),
    ("Dispositivos por estudiante", "DIVIDE ( SUM ( hechos_centro[dispositivos] ), SUM ( hechos_centro[estudiantes] ) )", D2),
    ("Centros que requieren tutoría", 'CALCULATE ( [Centros], hechos_centro[tipo_apoyo] IN { "Tutoría académica", "Tutoría + tecnología" } )', N0),
    ("Centros que requieren equipos", 'CALCULATE ( [Centros], hechos_centro[tipo_apoyo] IN { "Equipos y conectividad", "Tutoría + tecnología" } )', N0),
]
med = []
for n, e, fmt in MEASURES:
    x = {"name": n, "expression": e}
    if fmt:
        x["formatString"] = fmt
    med.append(x)
tables.append({"name": "Medidas",
               "columns": [{"name": "x", "dataType": "string", "sourceColumn": "x", "isHidden": True, "summarizeBy": "none"}],
               "partitions": [{"name": "Medidas", "mode": "import",
                               "source": {"type": "m", "expression": ["let", "    Origen = #table(type table [x = text], {})", "in", "    Origen"]}}],
               "measures": med})

RELS = [("hechos_estudiante", "periodo_codigo", "dim_periodo", "periodo_codigo"),
        ("hechos_centro", "periodo_codigo", "dim_periodo", "periodo_codigo"),
        ("hechos_estudiante", "centro_codigo", "dim_centro", "centro_codigo"),
        ("hechos_centro", "centro_codigo", "dim_centro", "centro_codigo"),
        ("dim_centro", "region_codigo", "dim_region", "region_codigo"),
        ("hechos_estudiante", "estudiante_codigo", "dim_estudiante", "estudiante_codigo"),
        ("seguimiento", "estudiante_codigo", "dim_estudiante", "estudiante_codigo")]
relationships = [{"name": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{a}.{b}->{c}.{d}")),
                  "fromTable": a, "fromColumn": b, "toTable": c, "toColumn": d} for a, b, c, d in RELS]

carpeta = os.path.abspath(DATA) + os.sep
model = {"name": NAME, "compatibilityLevel": 1567,
         "model": {"culture": "es-ES", "defaultPowerBIDataSourceVersion": "powerBI_V3",
                   "sourceQueryCulture": "es-ES", "dataAccessOptions": {"legacyRedirects": True, "returnErrorValuesAsNull": True},
                   "tables": tables, "relationships": relationships,
                   "expressions": [{"name": "CarpetaDatos", "kind": "m",
                                    "expression": json.dumps(carpeta) + ' meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]'}],
                   "annotations": [{"name": "PBI_QueryOrder", "value": json.dumps(["CarpetaDatos"] + TABLES + ["Medidas"])}]}}

# ------------------------------------------------------------------ informe
def lit(v):
    if isinstance(v, bool):
        return {"expr": {"Literal": {"Value": "true" if v else "false"}}}
    if isinstance(v, int):
        return {"expr": {"Literal": {"Value": f"{v}L"}}}
    if isinstance(v, float):
        return {"expr": {"Literal": {"Value": f"{v}D"}}}
    return {"expr": {"Literal": {"Value": "'" + v.replace("'", "''") + "'"}}}

def color(hexv):
    return {"solid": {"color": lit(hexv)}}

NOMBRES = {"fuente": "Fuente", "fila": "Fila", "motivo": "Motivo del rechazo", "registro_original": "Registro tal como llegó",
           "ejecucion_id": "Carga", "disparador": "Origen", "leidos": "Leídos", "rechazados": "Rechazados", "omitidos": "Omitidos",
           "estudiante_codigo": "Estudiante", "centro_nombre": "Centro", "grado": "Grado", "asistencia_pct": "Asistencia %",
           "promedio": "Promedio", "max_ausencias_consecutivas": "Ausencias seguidas", "nivel_alerta": "Nivel",
           "tendencia": "Tendencia", "motivos_texto": "Motivos", "region_nombre": "Región", "nivel_educativo": "Nivel educativo",
           "estudiantes": "Estudiantes", "prioritarios": "Prioritarios", "pct_prioritarios": "% prioritarios",
           "tiene_internet": "Internet (1 = sí)", "dispositivos_por_estudiante": "Disp./estudiante", "tipo_apoyo": "Tipo de apoyo",
           "grupo_kmeans": "Grupo k-means", "etiqueta": "Trimestre", "regla": "Regla", "dimension_calidad": "Dimensión"}
ALIAS = {}
def alias(entity):
    return ALIAS.setdefault(entity, "t%d" % len(ALIAS))

class Q:
    """Arma prototypeQuery y projections."""
    def __init__(self):
        self.ents, self.select, self.proj, self.order, self.colprops = [], [], {}, [], {}
    def _src(self, e):
        if e not in self.ents:
            self.ents.append(e)
        return {"SourceRef": {"Source": "s%d" % self.ents.index(e)}}
    def column(self, role, e, c, display=None):
        ref = f"{e}.{c}"
        display = display or NOMBRES.get(c)
        self.select.append({"Column": {"Expression": self._src(e), "Property": c}, "Name": ref})
        self.proj.setdefault(role, []).append({"queryRef": ref})
        if display:
            self.colprops[ref] = {"displayName": display}
        return self
    def measure(self, role, m, e="Medidas"):
        ref = f"{e}.{m}"
        self.select.append({"Measure": {"Expression": self._src(e), "Property": m}, "Name": ref})
        self.proj.setdefault(role, []).append({"queryRef": ref})
        return self
    def order_by(self, e, c, desc=True, measure=False):
        k = "Measure" if measure else "Column"
        self.order.append({"Direction": 2 if desc else 1, "Expression": {k: {"Expression": self._src(e), "Property": c}}})
        return self
    def build(self):
        q = {"Version": 2, "From": [{"Name": "s%d" % i, "Entity": e, "Type": 0} for i, e in enumerate(self.ents)],
             "Select": self.select}
        if self.order:
            q["OrderBy"] = self.order
        return q

def colref(e, c):
    return {"Column": {"Expression": {"SourceRef": {"Entity": e}}, "Property": c}}

def in_filter(e, c, values, negate=False):
    cond = {"In": {"Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "f"}}, "Property": c}}],
                   "Values": [[{"Literal": {"Value": "'" + v + "'"}}] for v in values]}}
    if negate:
        cond = {"Not": {"Expression": cond}}
    return {"Version": 2, "From": [{"Name": "f", "Entity": e, "Type": 0}], "Where": [{"Condition": cond}]}

NAVY = "#2F4A3A"
def title(text, size=12):
    return [{"properties": {"show": lit(True), "text": lit(text), "fontSize": lit(float(size)),
                            "fontColor": color("#5A3E2B"), "bold": lit(True), "fontFamily": lit("Segoe UI Semibold")}}]

def container(name, vtype, x, y, w, h, q=None, objects=None, vc=None, filters=None, extra=None):
    sv = {"visualType": vtype, "drillFilterOtherVisuals": True}
    if q is not None:
        sv["projections"] = q.proj
        sv["prototypeQuery"] = q.build()
        if q.colprops and vtype == "tableEx":
            sv["columnProperties"] = q.colprops
    if objects:
        sv["objects"] = objects
    vco = {"background": [{"properties": {"show": lit(True), "color": color("#FFFDF7"), "transparency": lit(0.0)}}],
           "border": [{"properties": {"show": lit(vtype not in ("textbox",)), "color": color("#E3D6BC"), "radius": lit(12.0)}}],
           "dropShadow": [{"properties": {"show": lit(vtype not in ("textbox", "slicer")), "color": color("#5A3E2B"),
                                          "transparency": lit(85.0), "preset": lit("BottomRight")}}],
           "padding": [{"properties": {"top": lit(8.0), "left": lit(10.0), "right": lit(10.0), "bottom": lit(6.0)}}]}
    if vc:
        vco.update(vc)
    vco["visualHeader"] = [{"properties": {"show": lit(False)}}]
    if vtype == "textbox":
        vco["padding"] = [{"properties": {"top": lit(0.0), "left": lit(0.0), "right": lit(0.0), "bottom": lit(0.0)}}]
    if vtype == "textbox" and not (vc and "background" in vc):
        vco["background"] = [{"properties": {"show": lit(False)}}]
    sv["vcObjects"] = vco
    if extra:
        sv.update(extra)
    cfg = {"name": name, "layouts": [{"id": 0, "position": {"x": x, "y": y, "z": 0, "width": w, "height": h}}],
           "singleVisual": sv}
    return {"x": x, "y": y, "z": 0, "width": w, "height": h, "config": json.dumps(cfg, ensure_ascii=False),
            "filters": json.dumps(filters or [], ensure_ascii=False)}

def textbox(name, x, y, w, h, runs, bg=None):
    paras = []
    for text, size, bold, col_ in runs:
        paras.append({"textRuns": [{"value": text, "textStyle": {"fontSize": f"{size}pt", "fontWeight": "bold" if bold else "normal",
                                                                   "color": col_, "fontFamily": ("Segoe Print" if size >= 18 else "Segoe UI Semibold") if bold else "Segoe UI"}}]})
    vc = None
    if bg:
        vc = {"background": [{"properties": {"show": lit(True), "color": color(bg), "transparency": lit(0.0)}}],
              "border": [{"properties": {"show": lit(False)}}]}
    return container(name, "textbox", x, y, w, h, objects={"general": [{"properties": {"paragraphs": paras}}]}, vc=vc)

def header(prefix, numero, pregunta, detalle):
    return [textbox(prefix + "_banda", 0, 0, 1280, 84, [(" ", 8, False, NAVY)], bg=NAVY),
            textbox(prefix + "_madera", 0, 84, 1280, 7, [(" ", 4, False, "#8B5E3C")], bg="#8B5E3C"),
            textbox(prefix + "_marca", 20, 10, 140, 70, [("EDU-ALERTA", 13, True, "#C8E6A0"), (f"Caso MEDUCA · pág. {numero} de 3", 8, False, "#D8CBB0")]),
            textbox(prefix + "_titulo", 165, 2, 625, 82, [(pregunta, 18, True, "#FFFDF5"), (detalle, 9, False, "#E8E0CC")])]

def card(name, x, y, w, h, measure, bg="#257DE0", fx_color=None, size=26.0):
    q = Q().measure("Values", measure)
    labels = {"fontSize": lit(size), "labelDisplayUnits": lit(1.0), "color": color("#FFFFFF"), "fontFamily": lit("Segoe UI Semibold")}
    if fx_color:
        labels["color"] = {"solid": {"color": {"expr": {"Measure": {"Expression": {"SourceRef": {"Entity": "Medidas"}}, "Property": fx_color}}}}}
    objs = {"labels": [{"properties": labels}],
            "categoryLabels": [{"properties": {"show": lit(True), "fontSize": lit(10.0), "color": color("#FFF4DE")}}]}
    vc = {"background": [{"properties": {"show": lit(True), "color": color(bg), "transparency": lit(0.0)}}],
          "border": [{"properties": {"show": lit(False), "radius": lit(14.0)}}]}
    return container(name, "card", x, y, w, h, q, objs, vc=vc)

def slicer(name, x, y, w, h, e, c, label, dropdown=True, single=False, default=None, sync=None, search=False):
    q = Q().column("Values", e, c)
    objs = {"data": [{"properties": {"mode": lit("Dropdown" if dropdown else "Basic")}}],
            "selection": [{"properties": {"singleSelect": lit(single), "strictSingleSelect": lit(single)}}],
            "header": [{"properties": {"show": lit(True), "text": lit(label), "fontColor": color("#8B5E3C"), "textSize": lit(9.0)}}],
            "items": [{"properties": {"fontColor": color(NAVY), "textSize": lit(10.0)}}]}
    if search:
        objs["general"] = [{"properties": {"selfFilterEnabled": lit(True)}}]
    if default:
        g = objs.setdefault("general", [{"properties": {}}])
        g[0]["properties"]["filter"] = {"filter": in_filter(e, c, [default])}
    extra = {"syncGroup": {"groupName": sync, "fieldChanges": True, "filterChanges": True}} if sync else None
    vc = {"border": [{"properties": {"show": lit(True), "color": color("#E3D6BC"), "radius": lit(10.0)}}]}
    return container(name, "slicer", x, y, w, h, q, objs, vc=vc, extra=extra)

def data_labels(show=True, pct=False):
    p = {"show": lit(show), "color": color("#252423"), "fontSize": lit(10.0), "labelDisplayUnits": lit(1.0)}
    if not pct:
        p["labelPrecision"] = lit(0)
    return [{"properties": p}]

def fill_for_value(e, c, value, hexv):
    return {"properties": {"fill": color(hexv)},
            "selector": {"data": [{"scopeId": {"Comparison": {"ComparisonKind": 0, "Left": colref(e, c),
                                                               "Right": {"Literal": {"Value": "'" + value + "'"}}}}}]}}

def fill_for_measure(m, hexv):
    return {"properties": {"fill": color(hexv)}, "selector": {"metadata": f"Medidas.{m}"}}

def table_visual(name, x, y, w, h, q, title_text, objects=None, filters=None):
    objs = {"columnHeaders": [{"properties": {"fontSize": lit(9.0), "bold": lit(True), "backColor": color("#6B4A32"), "fontColor": color("#FFF8EA")}}],
            "values": [{"properties": {"fontSize": lit(9.0), "fontColorPrimary": color("#3E2C1C"), "backColorPrimary": color("#FFFDF7"),
                                       "fontColorSecondary": color("#3E2C1C"), "backColorSecondary": color("#F7F1E3")}}],
            "grid": [{"properties": {"rowPadding": lit(2.0)}}],
            "total": [{"properties": {"totals": lit(False)}}]}
    if objects:
        for k, v in objects.items():
            objs.setdefault(k, []).extend(v)
    return container(name, "tableEx", x, y, w, h, q, objs, vc={"title": title(title_text)}, filters=filters)

TIPO_COLORES = {"Tutoría + tecnología": "#B5462F", "Tutoría académica": "#D9A441",
                "Equipos y conectividad": "#5E8C61", "Monitoreo regular": "#CBBFA8"}
SUB = "datos sintéticos"

# ---------------- página 1: calidad
p1 = header("p1", 1, "¿Podemos confiar en los datos?", "Lo revisa la Dirección de Tecnología de MEDUCA antes de cada decisión · " + SUB)
cw, gap, x0 = 196, 11, 24
for i, (m, fx) in enumerate([("Registros leídos", None), ("% aceptado", None), ("Valores corregidos", None),
                             ("Registros rechazados", None), ("Estado de los datos", "Color estado"), ("Última carga", None)]):
    p1.append(card(f"p1_card{i}", x0 + i * (cw + gap), 98, cw, 92, m, bg=["#5E8C61", "#7FA36B", "#8B5E3C", "#B5462F", "#2F4A3A", "#A07850"][i], fx_color=fx,
                   size=15.0 if m in ("Estado de los datos", "Última carga") else 26.0))
q = Q().column("Category", "calidad_correcciones", "regla").measure("Y", "Valores corregidos").order_by("Medidas", "Valores corregidos", measure=True)
p1.append(container("p1_corr", "barChart", 24, 202, 610, 225, q,
                    {"labels": data_labels(), "dataPoint": [{"properties": {"fill": color("#5E8C61")}}],
                     "categoryAxis": [{"properties": {"titleText": lit(""), "showAxisTitle": lit(False)}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Valores corregidos por regla (se corrige lo que tiene una sola lectura)")}))
q = Q().column("Category", "calidad_rechazos", "dimension_calidad").measure("Y", "Rechazos").order_by("Medidas", "Rechazos", measure=True)
p1.append(container("p1_rech", "barChart", 646, 202, 610, 225, q,
                    {"labels": data_labels(), "dataPoint": [{"properties": {"fill": color("#B5462F")}}],
                     "categoryAxis": [{"properties": {"showAxisTitle": lit(False)}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Registros rechazados por dimensión de calidad")}))
q = (Q().column("Values", "calidad_rechazos", "fuente").column("Values", "calidad_rechazos", "fila")
     .column("Values", "calidad_rechazos", "motivo").column("Values", "calidad_rechazos", "registro_original"))
p1.append(table_visual("p1_detalle", 24, 441, 830, 265, q, "Cada rechazo, con el valor tal como llegó"))
q = (Q().column("Values", "calidad_ejecuciones", "ejecucion_id").column("Values", "calidad_ejecuciones", "disparador")
     .column("Values", "calidad_ejecuciones", "leidos").column("Values", "calidad_ejecuciones", "rechazados")
     .column("Values", "calidad_ejecuciones", "omitidos"))
p1.append(table_visual("p1_bitacora", 866, 441, 390, 265, q, "Bitácora de cargas (la 2.ª no duplica)"))

# ---------------- página 2: prioridad
p2 = header("p2", 2, "¿A qué estudiantes atendemos primero?", "Lo usa la Coordinación de Seguimiento Académico para ordenar la atención · " + SUB)
p2 += [slicer("p2_periodo", 800, 14, 150, 58, "dim_periodo", "etiqueta", "Trimestre", single=True, default="2025 · T3", sync="periodo"),
       slicer("p2_nivel", 958, 14, 145, 58, "dim_centro", "nivel_educativo", "Nivel", sync="nivel"),
       slicer("p2_region", 1111, 14, 145, 58, "dim_region", "region_nombre", "Región", sync="region")]
cw = 238
for i, m in enumerate(["Tasa de asistencia", "Tasa de aprobación", "Prioritarios", "Preventivos", "% con señal previa"]):
    vcol = {"Prioritarios": "#DC3C3D", "Preventivos": "#C98A00"}.get(m)
    p2.append(card(f"p2_card{i}", 24 + i * (cw + 10), 98, cw, 92, m, bg=["#5E8C61", "#7FA36B", "#B5462F", "#C9932F", "#8B5E3C"][i]))
q = Q().column("Category", "dim_periodo", "etiqueta").measure("Y", "Prioritarios").measure("Y", "Preventivos")
p2.append(container("p2_evol", "columnChart", 24, 202, 400, 225, q,
                    {"labels": data_labels(), "dataPoint": [fill_for_measure("Prioritarios", "#B5462F"), fill_for_measure("Preventivos", "#D9A441")],
                     "legend": [{"properties": {"show": lit(True), "position": lit("Top")}}],
                     "categoryAxis": [{"properties": {"showAxisTitle": lit(False)}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Estudiantes en alerta por trimestre")}))
q = Q().measure("Y", "Motivo: asistencia").measure("Y", "Motivo: ausencias seguidas").measure("Y", "Motivo: promedio")
p2.append(container("p2_motivos", "clusteredBarChart", 436, 202, 400, 225, q,
                    {"labels": data_labels(),
                     "dataPoint": [fill_for_measure("Motivo: asistencia", "#3F6B46"), fill_for_measure("Motivo: ausencias seguidas", "#7FA36B"),
                                   fill_for_measure("Motivo: promedio", "#B9D4A3")],
                     "legend": [{"properties": {"show": lit(True), "position": lit("Top")}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Motivos de los prioritarios (pueden ser varios)")}))
p2.append(slicer("p2_est", 848, 202, 408, 58, "dim_estudiante", "estudiante_codigo", "Trayectoria del estudiante",
                 single=True, default="E-0042", search=True))
q = Q().column("Category", "dim_periodo", "etiqueta").measure("Y", "Tasa de asistencia")
p2.append(container("p2_tray", "lineChart", 848, 262, 408, 165, q,
                    {"labels": data_labels(pct=True), "dataPoint": [fill_for_measure("Tasa de asistencia", "#8B5E3C")],
                     "lineStyles": [{"properties": {"strokeWidth": lit(3.0), "showMarker": lit(True)}}],
                     "categoryAxis": [{"properties": {"showAxisTitle": lit(False)}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Asistencia del estudiante elegido")}))
q = (Q().column("Values", "hechos_estudiante", "estudiante_codigo").column("Values", "dim_centro", "centro_nombre")
     .column("Values", "hechos_estudiante", "grado").column("Values", "hechos_estudiante", "asistencia_pct")
     .column("Values", "hechos_estudiante", "promedio").column("Values", "hechos_estudiante", "max_ausencias_consecutivas")
     .column("Values", "hechos_estudiante", "nivel_alerta").column("Values", "hechos_estudiante", "tendencia")
     .column("Values", "hechos_estudiante", "motivos_texto")
     .order_by("hechos_estudiante", "nivel_alerta", desc=False))
nivel_bg = {"values": [{"properties": {"backColor": {"solid": {"color": {"expr": {"Measure": {"Expression": {"SourceRef": {"Entity": "Medidas"}}, "Property": "Color nivel"}}}}}},
                        "selector": {"data": [{"dataViewWildcard": {"matchingOption": 1}}], "metadata": "hechos_estudiante.nivel_alerta"}}]}
filt = [{"name": "f_nivel", "expression": colref("hechos_estudiante", "nivel_alerta"),
         "filter": in_filter("hechos_estudiante", "nivel_alerta", ["regular"], negate=True), "type": "Categorical", "howCreated": 1}]
p2.append(table_visual("p2_lista", 24, 441, 1232, 265, q, "Estudiantes en alerta (prioritarios primero)", nivel_bg, filt))

# ---------------- página 3: apoyo
p3 = header("p3", 3, "¿Qué centros reciben tutoría o equipos?", "Lo usa la Dirección de Planificación Educativa para asignar el apoyo · " + SUB)
p3 += [slicer("p3_periodo", 800, 14, 150, 58, "dim_periodo", "etiqueta", "Trimestre", single=True, default="2025 · T3", sync="periodo"),
       slicer("p3_nivel", 958, 14, 145, 58, "dim_centro", "nivel_educativo", "Nivel", sync="nivel"),
       slicer("p3_region", 1111, 14, 145, 58, "dim_region", "region_nombre", "Región", sync="region")]
cw = 299
for i, m in enumerate(["Centros que requieren tutoría", "Centros que requieren equipos", "Conectividad", "Dispositivos por estudiante"]):
    p3.append(card(f"p3_card{i}", 24 + i * (cw + 12), 98, cw, 92, m, bg=["#B5462F", "#5E8C61", "#7FA36B", "#8B5E3C"][i]))
q = (Q().column("Category", "dim_centro", "centro_nombre").column("Series", "hechos_centro", "tipo_apoyo")
     .measure("X", "Dispositivos por estudiante").measure("Y", "% prioritarios"))
p3.append(container("p3_disp", "scatterChart", 24, 202, 700, 300, q,
                    {"dataPoint": [fill_for_value("hechos_centro", "tipo_apoyo", k, v) for k, v in TIPO_COLORES.items()],
                     "legend": [{"properties": {"show": lit(True), "position": lit("Top")}}],
                     "categoryAxis": [{"properties": {"showAxisTitle": lit(True), "titleText": lit("Dispositivos por estudiante")}}],
                     "valueAxis": [{"properties": {"showAxisTitle": lit(True), "titleText": lit("% de estudiantes en prioridad")}}],
                     "markerShape": [{"properties": {"markerSize": lit(6)}}],
                     "y1AxisReferenceLine": [{"properties": {"show": lit(True), "value": lit(0.15), "lineColor": color("#8B5E3C"),
                                                             "style": lit("dashed"), "displayName": lit("15 % prioritarios")}, "selector": {"id": "1"}}]},
                    vc={"title": title("Cada punto es un centro: sobre la línea de 15 % recibe tutoría; el color es el tipo de apoyo")}))
q = Q().column("Category", "hechos_centro", "tipo_apoyo").measure("Y", "Centros").order_by("Medidas", "Centros", measure=True)
p3.append(container("p3_tipos", "clusteredBarChart", 736, 202, 520, 300, q,
                    {"labels": data_labels(), "dataPoint": [fill_for_value("hechos_centro", "tipo_apoyo", k, v) for k, v in TIPO_COLORES.items()],
                     "categoryAxis": [{"properties": {"showAxisTitle": lit(False)}}],
                     "valueAxis": [{"properties": {"show": lit(False)}}]},
                    vc={"title": title("Centros por tipo de apoyo")}))
q = (Q().column("Values", "dim_centro", "centro_nombre").column("Values", "dim_region", "region_nombre")
     .column("Values", "dim_centro", "nivel_educativo").column("Values", "hechos_centro", "estudiantes")
     .column("Values", "hechos_centro", "prioritarios").column("Values", "hechos_centro", "pct_prioritarios")
     .column("Values", "hechos_centro", "tiene_internet").column("Values", "hechos_centro", "dispositivos_por_estudiante")
     .column("Values", "hechos_centro", "tipo_apoyo").column("Values", "hechos_centro", "grupo_kmeans")
     .order_by("hechos_centro", "pct_prioritarios"))
filt = [{"name": "f_tipo", "expression": colref("hechos_centro", "tipo_apoyo"),
         "filter": in_filter("hechos_centro", "tipo_apoyo", ["Monitoreo regular"], negate=True), "type": "Categorical", "howCreated": 1}]
p3.append(table_visual("p3_lista", 24, 516, 1232, 190, q, "Centros que reciben apoyo (mayor % de prioritarios primero)", filters=filt))

def no_filter(src, targets):
    return [{"source": src, "target": t, "type": 3} for t in targets]

def section(name, display, ordinal, visuals, rels=None):
    cfg = {"objects": {"background": [{"properties": {"color": color("#F6F0E1"), "transparency": lit(0.0)}}],
                   "outspace": [{"properties": {"color": color("#EDE3CC"), "transparency": lit(0.0)}}]}}
    if rels:
        cfg["relationships"] = rels
    return {"name": name, "displayName": display, "displayOption": 1, "width": 1280, "height": 720, "ordinal": ordinal,
            "config": json.dumps(cfg, ensure_ascii=False), "filters": "[]", "visualContainers": visuals}

p2_rels = (no_filter("p2_periodo", ["p2_evol", "p2_tray"]) + no_filter("p2_nivel", ["p2_tray"]) + no_filter("p2_region", ["p2_tray"])
           + no_filter("p2_est", [v for v in ["p2_card0", "p2_card1", "p2_card2", "p2_card3", "p2_card4", "p2_evol", "p2_motivos", "p2_lista"]]))
report = {"config": json.dumps({"version": "5.43", "themeCollection": {}, "activeSectionIndex": 0,
                                "defaultDrillFilterOtherVisuals": True, "settings": {"useStylableVisualContainerHeader": True}}),
          "layoutOptimization": 0, "resourcePackages": [],
          "sections": [section("calidad", "1 · Calidad", 0, p1), section("prioridad", "2 · Prioridad", 1, p2, p2_rels),
                       section("apoyo", "3 · Apoyo", 2, p3)]}

# ------------------------------------------------------------------ escribir
for d in (SM, RP):
    if os.path.isdir(d):
        shutil.rmtree(d)
os.makedirs(SM); os.makedirs(RP)
def wj(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
wj(os.path.join(ROOT, f"{NAME}.pbip"), {"version": "1.0", "artifacts": [{"report": {"path": f"{NAME}.Report"}}],
                                        "settings": {"enableAutoRecovery": True}})
wj(os.path.join(SM, "definition.pbism"), {"version": "1.0", "settings": {}})
wj(os.path.join(SM, "model.bim"), model)
wj(os.path.join(RP, "definition.pbir"), {"version": "1.0", "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}, "byConnection": None}})
wj(os.path.join(RP, "report.json"), report)
print("ok:", ROOT)
