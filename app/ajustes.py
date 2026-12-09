"""
Ajustes que se cambian desde la app (PC o web): precios de la luz, contrato de potencia,
batería e inversor, y la disposición de las placas de la vista 3D.

  - actuales(cfg)   -> los ajustes vigentes (con valores por defecto donde falte algo)
  - limpiar(datos)  -> valida lo que llega de la web; lanza AjusteError si algo no vale
  - aplicar(cfg, a) -> config.json con los ajustes ya puestos (sin tocar credenciales)

Lo usan server.py (app del PC) y los scripts de la nube (que reciben los ajustes cifrados).
"""
import copy


class AjusteError(ValueError):
    pass


# campo: (mínimo, máximo, por defecto)
INSTALACION = {
    "bateria_kwh": (0.5, 100, 10.24),
    "soc_suelo": (0, 90, 20),
    "soc_reserva_valle": (0, 100, 50),
    "carga_red_kw": (0.1, 20, 2.0),
    "inversor_kw": (0.5, 50, 6.0),
    "consumo_diario_kwh_estimado": (0.5, 200, 10),
}
CONTRATO = {
    "p1_kw": (0.5, 50, None),            # punta + llano (2.0TD)
    "p2_kw": (0.5, 50, None),            # valle
    "p1_eur_kw_dia": (0, 1, 0.09),
    "p2_eur_kw_dia": (0, 1, 0.01),
}


def precios_por_defecto(cfg):
    inst = cfg.get("instalacion", {})
    return {
        "compra": {"modo": "tramos", "fijo": 0.15, "tramos": [
            {"nombre": "valle", "horas": [[0, 8]], "findesemana": True, "precio": inst.get("precio_valle_eur_kwh", 0.10)},
            {"nombre": "llano", "horas": [[8, 10], [14, 18], [22, 24]], "precio": 0.15},
            {"nombre": "punta", "horas": [[10, 14], [18, 22]], "precio": inst.get("precio_punta_eur_kwh", 0.21)}]},
        "excedente": {"modo": "fijo", "fijo": inst.get("precio_excedente_eur_kwh", 0.06),
                      "tramos": [{"nombre": "todo el día", "horas": [[0, 24]], "precio": 0.06}]},
    }


def actuales(cfg):
    inst = cfg.get("instalacion", {})
    pot = float(inst.get("potencia_contratada_kw", 3.3))
    con = dict(cfg.get("contrato") or {})
    contrato = {k: float(con[k]) if con.get(k) is not None else (pot if d is None else d)
                for k, (_, _, d) in CONTRATO.items()}
    return {
        "precios": cfg.get("precios") or precios_por_defecto(cfg),
        "instalacion": {k: float(inst.get(k, d)) for k, (_, _, d) in INSTALACION.items()},
        "contrato": contrato,
        "placas": cfg.get("placas"),
    }


def _num(v, lo, hi, que):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise AjusteError(f"{que}: no es un número")
    if x != x or not (lo <= x <= hi):
        raise AjusteError(f"{que}: fuera de rango ({lo}–{hi}): {v}")
    return x


def limpiar_precios(data):
    """Valida y normaliza los precios. Devuelve (precios, avisos)."""
    if not isinstance(data, dict):
        raise AjusteError("formato de precios no válido")
    out, warns = {}, []
    for kind, modes, dflt in (("compra", ("fijo", "tramos", "pvpc"), 0.15),
                              ("excedente", ("fijo", "tramos", "spot"), 0.06)):
        sec = data.get(kind)
        if not isinstance(sec, dict) or sec.get("modo") not in modes:
            raise AjusteError(f"{kind}: modo no válido")
        tramos = []
        for i, t in enumerate(sec.get("tramos") or []):
            if not isinstance(t, dict):
                raise AjusteError(f"{kind}: tramo {i + 1} no válido")
            nombre = str(t.get("nombre") or f"tramo {i + 1}")[:30]
            horas = []
            for rng in t.get("horas") or []:
                try:
                    a, b = int(rng[0]), int(rng[1])
                except (TypeError, ValueError, IndexError):
                    raise AjusteError(f"{kind} · {nombre}: horas no válidas")
                if not (0 <= a < b <= 24):
                    raise AjusteError(f"{kind} · {nombre}: tramo {a}-{b} no válido (usa p. ej. 0-8)")
                horas.append([a, b])
            tramos.append({"nombre": nombre, "horas": horas,
                           "precio": _num(t.get("precio"), 0, 2, f"{kind} · {nombre} (€/kWh)"),
                           "findesemana": bool(t.get("findesemana"))})
        fijo = _num(sec.get("fijo", dflt), 0, 2, f"{kind} (€/kWh)")
        if sec["modo"] == "tramos":
            if not tramos:
                raise AjusteError(f"{kind}: el modo por tramos necesita al menos un tramo")
            cover = [sum(1 for t in tramos for a, b in t["horas"] if a <= h < b) for h in range(24)]
            gaps = [h for h, c in enumerate(cover) if c == 0]
            dup = [h for h, c in enumerate(cover) if c > 1]
            if gaps:
                warns.append(f"{kind}: horas sin tramo {gaps} → se les aplica el precio fijo ({fijo} €)")
            if dup:
                warns.append(f"{kind}: horas en más de un tramo {dup} → manda el primero de la lista")
        out[kind] = {"modo": sec["modo"], "fijo": fijo, "tramos": tramos}
    return out, warns


def _limpiar_placas(p):
    if not isinstance(p, dict) or not isinstance(p.get("rows"), list) or not p["rows"]:
        raise AjusteError("placas: formato no válido")
    rows = []
    for r in p["rows"][:8]:
        if not isinstance(r, dict):
            raise AjusteError("placas: hilera no válida")
        rows.append({"cols": int(_num(r.get("cols"), 1, 10, "placas por hilera")),
                     "tilt": int(_num(r.get("tilt"), 0, 60, "inclinación")),
                     "azi": int(_num(r.get("azi"), -90, 90, "orientación"))})
    o = p.get("obs") if isinstance(p.get("obs"), dict) else {}
    obs = {"on": bool(o.get("on")), "type": "arbol" if o.get("type") == "arbol" else "edificio",
           "h": _num(o.get("h", 6), 1, 40, "altura del obstáculo"),
           "dist": _num(o.get("dist", 8), 1, 100, "distancia del obstáculo"),
           "az": _num(o.get("az", 0), -180, 180, "dirección del obstáculo"),
           "halfW": _num(o.get("halfW", 2.5), 0.5, 10, "anchura del obstáculo")}
    return {"rows": rows, "sep": _num(p.get("sep", 0.2), 0, 0.9, "separación"), "obs": obs,
            "ts": int(_num(p.get("ts", 0), 0, 1e14, "fecha"))}


def limpiar(data):
    """Valida un bloque de ajustes (puede traer solo algunas secciones). Devuelve (ajustes, avisos)."""
    if not isinstance(data, dict):
        raise AjusteError("formato de ajustes no válido")
    out, warns = {}, []
    if data.get("precios") is not None:
        out["precios"], warns = limpiar_precios(data["precios"])
    for sec, campos, nombre in (("instalacion", INSTALACION, "batería/inversor"), ("contrato", CONTRATO, "contrato")):
        if data.get(sec) is None:
            continue
        if not isinstance(data[sec], dict):
            raise AjusteError(f"{nombre}: formato no válido")
        out[sec] = {k: _num(data[sec][k], lo, hi, k.replace("_", " "))
                    for k, (lo, hi, _) in campos.items() if data[sec].get(k) is not None}
    if out.get("instalacion"):
        i = out["instalacion"]
        if i.get("soc_suelo") is not None and i.get("soc_reserva_valle") is not None and i["soc_reserva_valle"] < i["soc_suelo"]:
            warns.append("la reserva de noche es menor que el mínimo de descarga: se usará el mínimo")
    if data.get("placas") is not None:
        out["placas"] = _limpiar_placas(data["placas"])
    return out, warns


def aplicar(cfg, aj):
    """Devuelve una copia de cfg con los ajustes puestos. Las credenciales no se tocan."""
    cfg = copy.deepcopy(cfg)
    if not aj:
        return cfg
    inst = cfg.setdefault("instalacion", {})
    if aj.get("precios"):
        cfg["precios"] = aj["precios"]
        compra = aj["precios"]["compra"]
        if compra["modo"] == "tramos" and compra["tramos"]:
            ps = [t["precio"] for t in compra["tramos"]]
            inst["precio_valle_eur_kwh"], inst["precio_punta_eur_kwh"] = min(ps), max(ps)
        elif compra["modo"] == "fijo":
            inst["precio_valle_eur_kwh"] = inst["precio_punta_eur_kwh"] = compra["fijo"]
    if aj.get("instalacion"):
        inst.update(aj["instalacion"])
        if inst.get("soc_reserva_valle", 0) < inst.get("soc_suelo", 0):
            inst["soc_reserva_valle"] = inst["soc_suelo"]
    if aj.get("contrato"):
        cfg["contrato"] = {**(cfg.get("contrato") or {}), **aj["contrato"]}
        if cfg["contrato"].get("p1_kw"):
            inst["potencia_contratada_kw"] = cfg["contrato"]["p1_kw"]
    if aj.get("placas"):
        cfg["placas"] = aj["placas"]
    return cfg


def mezclar(viejo, nuevo):
    """Une dos bloques de ajustes: las secciones de 'nuevo' sustituyen a las de 'viejo'."""
    out = dict(viejo or {})
    for k, v in (nuevo or {}).items():
        if k in ("instalacion", "contrato") and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out
