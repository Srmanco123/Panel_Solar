"""
Genera una INSTANTÁNEA autocontenida del panel (para abrir en el móvil / publicar en web sin servidor).
Reutiliza los endpoints reales vía test_client y hornea los datos dentro del HTML como
window.__SNAP__; la propia web detecta esa variable y lee de ahí en vez de llamar al servidor.

Lo que se publica NO lleva: credenciales, id de planta, nombre/dirección ni coordenadas exactas.
"""
import json
import time
import os
import sys
import datetime as dt

import server

HERE = os.path.dirname(os.path.abspath(__file__))
c = server.app.test_client()


def jget(path, required=False):
    r = c.get(path)
    data = r.get_json(silent=True)
    if r.status_code != 200 or data is None:
        if required:
            raise RuntimeError(f"{path} -> {r.status_code}: {(data or {}).get('error', 'sin respuesta')}")
        return None
    return data


BTN = ('<button type="button" id="{id}" style="font:600 .8rem system-ui,sans-serif;padding:7px 14px;'
       'border-radius:8px;border:1px solid var(--line);background:var(--surface);color:var(--fg);cursor:pointer">'
       '{txt}</button>')

# Lanza el workflow en GitHub, sigue su progreso y recarga al terminar (~2 min).
# window.panelRun(inputs) lo usan el botón «Actualizar ahora» y «Guardar ajustes» (que manda los ajustes cifrados).
DISPATCH_JS = r"""<script>(function(){
var C=__CFG__,b=document.getElementById("snap-now"),m=document.getElementById("snap-msg");
var H={"Authorization":"Bearer "+C.t,"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"};
var API="https://api.github.com/repos/"+C.r+"/actions";
var sleep=function(ms){return new Promise(function(r){setTimeout(r,ms)})};
window.panelRun=async function(extra,say){
  say=say||function(){};
  var inputs=Object.assign({},C.s?{solo:C.s}:{},extra||{});
  var t0=Date.now()-15000,run=null,start=Date.now();
  var r=await fetch(API+"/workflows/"+C.w+"/dispatches",{method:"POST",headers:H,body:JSON.stringify(Object.keys(inputs).length?{ref:"main",inputs:inputs}:{ref:"main"})});
  if(r.status!==204) throw new Error(r.status===401||r.status===403?"el permiso (token) ha caducado o no es válido":r.status===422?"falta actualizar el workflow en GitHub (no admite estos datos)":"GitHub respondió "+r.status);
  while(Date.now()-start<8*60000){
    await sleep(8000);
    var j=await (await fetch(API+"/workflows/"+C.w+"/runs?event=workflow_dispatch&per_page=5",{headers:H,cache:"no-store"})).json();
    run=(j.workflow_runs||[]).filter(function(x){return Date.parse(x.created_at)>=t0;}).pop()||run;
    var s=Math.round((Date.now()-start)/1000);
    if(!run){say("Esperando a que GitHub arranque… ("+s+" s)");continue;}
    if(run.status!=="completed"){say((run.status==="queued"?"En cola":"Descargando datos de Deye y regenerando el panel")+"… ("+s+" s, suele tardar 1–3 min)");continue;}
    if(run.conclusion!=="success") throw new Error("la actualización falló en GitHub ("+run.conclusion+")");
    say("¡Listo! Cargando los datos nuevos…");await sleep(4000);
    location.replace(location.pathname+"?t="+Date.now());return;
  }
  throw new Error("está tardando demasiado; prueba «Recargar» en unos minutos");
};
function say(t,bad){m.style.display="block";m.style.color=bad?"var(--bad,#c0392b)":"inherit";m.textContent=t;}
if(b)b.onclick=async function(){
  b.disabled=true;b.textContent="Actualizando…";
  try{await window.panelRun(null,say);}
  catch(e){say("No se pudo actualizar: "+e.message,true);b.disabled=false;b.textContent="⚡ Actualizar ahora";}
};})();</script>"""


CURVAS = os.path.join(HERE, "curvas")


def curvas_actualizar(months, today, max_nuevos):
    """Curvas de cada 5 min de TODOS los días con datos, guardadas por meses en curvas/AAAA-MM.json.
    La nube las cifra y publica aparte (c/AAAA-MM.json) y la web solo abre el mes que se consulta.
    En cada ejecución se añaden hasta max_nuevos días que falten (los más recientes primero)."""
    os.makedirs(CURVAS, exist_ok=True)
    ip = os.path.join(CURVAS, "_index.json")
    try:
        with open(ip, encoding="utf-8") as fh:
            idx = json.load(fh)
    except (OSError, ValueError):
        idx = {}
    # primer día con datos: el más antiguo con producción o consumo en los meses
    primero = None
    for ym, m in months.items():
        for r in (m.get("rows") or []):
            if (r.get("gen") or 0) > 0 or (r.get("cons") or 0) > 0:
                d = f"{ym}-{int(r['label']):02d}"
                primero = d if primero is None or d < primero else primero
    ayer = (today - dt.timedelta(days=1)).isoformat()
    if not primero or primero > ayer:
        return {"meses": sorted(k for k, v in idx.items() if v.get("n"))}
    mes_actual = today.isoformat()[:7]
    nuevos = fallos = 0
    motivo = ultimo_fallo = ""
    seguidos = 0
    parar = False
    cur = dt.date.fromisoformat(ayer)
    lo = dt.date.fromisoformat(primero)
    porm = {}
    while cur >= lo:
        porm.setdefault(cur.isoformat()[:7], []).append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    for ym in sorted(porm, reverse=True):
        info = idx.get(ym) or {}
        if info.get("full"):
            continue
        fp = os.path.join(CURVAS, ym + ".json")
        try:
            with open(fp, encoding="utf-8") as fh:
                mes = json.load(fh)
        except (OSError, ValueError):
            mes = {}
        cambio = False
        for d in porm[ym]:
            if d in mes or nuevos >= max_nuevos or parar:
                continue
            if nuevos:
                time.sleep(0.3)               # sin prisas: Deye corta si se le piden muchos días seguidos
            r = c.get(f"/api/day?date={d}")
            dd = r.get_json(silent=True) if r.status_code == 200 else None
            nuevos += 1
            if dd is None:
                fallos += 1
                if not motivo:
                    import re as _re
                    try:
                        with server.app.app_context():
                            server._hist(d, d, 1)
                        txt = str((r.get_json(silent=True) or {}).get("error") or r.status_code)
                    except Exception as e:           # el mensaje real de Deye (código y texto)
                        txt = f"{type(e).__name__}: {e}"
                    txt = _re.sub(r"https?://\S+", "<url>", txt)
                    motivo = f"{d}: " + _re.sub(r"-?\d{1,3}\.\d{3,}", "<num>", txt)[:150]
                ultimo_fallo = d
                seguidos += 1
                if seguidos >= 4:             # Deye nos frena: lo que falte se carga en la próxima pasada
                    parar = True
                continue                      # Deye no respondió: se reintenta en la próxima
            seguidos = 0
            mes[d] = dd if dd.get("series") else {"date": d, "series": [], "totals": {}, "price_curve": [], "missing": True}
            cambio = True
        if cambio:
            with open(fp, "w", encoding="utf-8") as fh:
                json.dump(mes, fh, ensure_ascii=False, separators=(",", ":"))
        idx[ym] = {"n": len(mes), "full": ym < mes_actual and all(d in mes for d in porm[ym])}
    with open(ip, "w", encoding="utf-8") as fh:
        json.dump(idx, fh)
    total = sum(v.get("n", 0) for v in idx.values())
    print(f"INFO curvas: desde {primero} · {total} días guardados · {nuevos - fallos} nuevos · {fallos} sin respuesta de Deye"
          + (f" (de {ultimo_fallo} a {motivo[:10]}; motivo: {motivo[12:]})" if fallos else ""))
    return {"meses": sorted(k for k, v in idx.items() if v.get("n")), "primero": primero}


def picos_desde_curvas():
    """Los picos por hora salen de las curvas ya descargadas: no hace falta volver a pedírselas a Deye."""
    pp = os.path.join(HERE, "picos.json")
    try:
        with open(pp, encoding="utf-8") as fh:
            st = json.load(fh)
        dias = st.get("dias") if isinstance(st.get("dias"), dict) else {}
    except (OSError, ValueError, AttributeError):
        dias = {}
    hoy = dt.date.today().isoformat()
    lo = (dt.date.today() - dt.timedelta(days=366)).isoformat()
    n = 0
    for fn in sorted(os.listdir(CURVAS)) if os.path.isdir(CURVAS) else []:
        if fn.startswith("_") or not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(CURVAS, fn), encoding="utf-8") as fh:
                mes = json.load(fh)
        except (OSError, ValueError):
            continue
        for d, dd in mes.items():
            if d >= hoy or d < lo or (d in dias and not dias[d].get("p")):
                continue
            imp, con = [None] * 24, [None] * 24
            gen = exp = 0.0
            for r in (dd.get("series") or []):
                h = min(23, max(0, int(r.get("t") or 0)))
                imp[h] = max(imp[h] or 0.0, r.get("purchase") or 0.0)
                con[h] = max(con[h] or 0.0, r.get("cons") or 0.0)
                gen, exp = max(gen, r.get("gen") or 0.0), max(exp, r.get("export") or 0.0)
            r2 = lambda v: None if v is None else round(v, 2)
            dias[d] = ({"i": [r2(v) for v in imp], "c": [r2(v) for v in con], "g": round(gen, 2), "e": round(exp, 2)}
                       if dd.get("series") else {"z": 1})
            n += 1
    if n:
        with open(pp + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"v": 1, "dias": dict(sorted(dias.items()))}, fh, separators=(",", ":"))
        os.replace(pp + ".tmp", pp)


def build():
    today = dt.date.today()
    year = today.year
    overview = jget("/api/overview", required=True)
    # anonimizar: sin nombre/dirección, sin id, coordenadas redondeadas (~10 km)
    st = overview.get("station") or {}
    st["name"] = "Mi instalación solar"
    st.pop("id", None)
    for k in ("lat", "lon"):
        if st.get(k) is not None:
            st[k] = round(float(st[k]), 1)
    yr = jget(f"/api/year?y={year}", required=True)
    # todos los años con datos en Deye (hacia atrás hasta el primero vacío)
    years = {year: yr}
    for y in range(year - 1, year - 11, -1):
        r = jget(f"/api/year?y={y}")
        if not r or not any((x.get("gen") or 0) > 0 or (x.get("cons") or 0) > 0 for x in (r.get("rows") or [])):
            break
        years[y] = r
    months = {}
    for y, r in years.items():
        for row in (r.get("rows") or []):
            if not ((row.get("gen") or 0) > 0 or (row.get("cons") or 0) > 0):
                continue
            ym = f"{y}-{int(row['label']):02d}"
            m = jget(f"/api/month?ym={ym}")
            if m:
                months[ym] = m
    days = {}
    for i in range(0, 15):          # hoy (en curso) + últimos 14 días con curva intradía
        d = (today - dt.timedelta(days=i)).isoformat()
        dd = jget(f"/api/day?date={d}")
        if dd and dd.get("series"):
            days[d] = dd
    curvas = curvas_actualizar(months, today, int(os.environ.get("CURVAS_MAX", "90")))
    picos_desde_curvas()
    desde = curvas.pop("primero", None) or ""
    model = jget("/api/model")
    if model:
        model.pop("lat", None)
    data = {
        "overview": overview,
        "year": yr, "yearNum": year,
        "years": years,
        "months": months,
        "days": days,
        "curvas": curvas,
        "forecast": jget("/api/forecast?days=7"),
        "model": model,
        "prices": jget("/api/prices"),
        "ajustes": jget("/api/ajustes"),
        # picos de potencia: los días que falten, al mismo ritmo que las curvas (Deye ya está en caché)
        "picos": jget(f"/api/picos?max={int(os.environ.get('CURVAS_MAX', '90'))}&desde={desde}"),
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dayList": sorted(days.keys()),
    }

    html = open(os.path.join(HERE, "webapp", "index.html"), encoding="utf-8").read()
    # 1) datos horneados, antes del script principal. "</" escapado para que ningún texto cierre el <script>.
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    marker = "<script>\nconst css="
    assert html.count(marker) == 1, "no encontré dónde inyectar los datos"
    html = html.replace(marker, "<script>window.__SNAP__=" + blob + ";</script>\n" + marker)
    # 2) aviso de instantánea antes de los KPIs
    # «Actualizar ahora»: solo en la web cifrada y si GitHub Actions nos pasa un token que únicamente puede
    # lanzar la actualización de este repo (va dentro del panel cifrado: solo lo tiene quien entra con la clave)
    tok, repo = os.environ.get("PANEL_DISPATCH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    # --web: candado propio (Panel_Solar). --boton: solo inyecta el boton+token, sin candar aqui
    # (lo cifra despues lock_multi en la app compartida). El token queda dentro del cifrado.
    dispatch = {"t": tok, "r": repo, "w": "actualizar.yml"} if (("--web" in sys.argv or "--boton" in sys.argv) and tok and repo) else None
    # En la app compartida, cada boton actualiza SOLO a su persona (route_id, no el email: es un hash,
    # no un dato privado). Panel_Solar no pone PANEL_DISPATCH_SOLO -> C.s ausente -> actualiza todo igual.
    if dispatch and os.environ.get("PANEL_DISPATCH_SOLO", ""):
        dispatch["s"] = os.environ["PANEL_DISPATCH_SOLO"]
    dias =", ".join(f"{d[8:10]}/{d[5:7]}" for d in data["dayList"]) or "—"
    gen_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    banner = ('<div style="background:var(--surface2);color:var(--fg);border:1px solid var(--line);border-radius:10px;'
              'padding:8px 12px;margin:8px 0;font:500 .78rem system-ui,sans-serif;display:flex;gap:10px;'
              'align-items:center;flex-wrap:wrap"><span style="flex:1 1 260px">Instantánea · datos del '
              + data["generated"] + ' <b id="snap-age" data-gen="' + gen_iso + '"></b> · se actualiza sola cada hora durante el día · '
              'curva intradía: ' + dias + '.' + (' Los ajustes se guardan desde la pestaña Ajustes.' if dispatch else ' Los ajustes se cambian en la app del PC.') + '</span>'
              + BTN.format(id="snap-reload", txt="↻ Recargar")
              + (BTN.format(id="snap-now", txt="⚡ Actualizar ahora") if dispatch else "")
              + '<span id="snap-msg" style="flex-basis:100%;display:none"></span></div>'
              '<script>(function(){var a=document.getElementById("snap-age"),g=new Date(a.dataset.gen);'
              'function age(){var m=Math.round((Date.now()-g)/60000);a.textContent=m<1?"(ahora)":m<60?"(hace "+m+" min)":'
              '"(hace "+Math.floor(m/60)+" h "+(m%60)+" min)";}age();setInterval(age,60000);'
              'document.getElementById("snap-reload").onclick=function(){this.disabled=true;this.textContent="Cargando…";'
              'location.replace(location.pathname+"?t="+Date.now());};})();</script>'
              + (DISPATCH_JS.replace("__CFG__", json.dumps(dispatch)) if dispatch else ""))
    assert '<div class="kpis" id="kpis">' in html
    html = html.replace('<div class="kpis" id="kpis">', banner + '<div class="kpis" id="kpis">', 1)

    # 3) cinturón de seguridad: nada sensible puede acabar en el archivo publicado
    cfg = server.S()["cfg"]
    secretos = [cfg.get(k) for k in ("appSecret", "password", "password_sha256", "email", "appId")]
    secretos += [str(cfg.get("stationId") or ""), str(server.S()["sid"]), str(cfg.get("deviceSn") or "")]
    for sec in secretos:
        if sec and len(str(sec)) >= 6 and str(sec) in html:
            raise RuntimeError("ABORTADO: la instantánea contendría un dato privado de config.json")

    # 4) candado (usuario + contraseña) para la web publicada
    if "--web" in sys.argv:
        import lock
        cred = lock.load_credentials(cfg)
        if not cred:
            raise RuntimeError("falta clave-web.json: la web no se publica sin usuario y contraseña")
        html = lock.encrypt_page(html, *cred)
        for sec in secretos + list(cred) + ([dispatch["t"]] if dispatch else []):
            if sec and len(str(sec)) >= 4 and str(sec) in html:
                raise RuntimeError("ABORTADO: el candado contendría un dato privado")
        print("Candado: cifrado con usuario y contraseña (AES-256-GCM, PBKDF2 600 000 it.)")

    out = os.path.join(HERE, "snapshot-panel.html")
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(html)
    os.replace(tmp, out)
    print("OK ->", out, f"({len(html) // 1024} KB)")
    print("meses:", list(months.keys()))
    print("días con intradía:", data["dayList"])


if __name__ == "__main__":
    try:
        build()
    except Exception as e:
        print("ERROR al generar la instantánea:", e)
        sys.exit(1)
