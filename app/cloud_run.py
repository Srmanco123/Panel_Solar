"""
Actualización en la nube (GitHub Actions): caja fuerte -> histórico Deye -> reentreno -> panel cifrado.

Los registros de GitHub Actions de un repositorio público los puede leer cualquiera, así que aquí
NO se imprime nada de los pasos internos (llevan id de planta y coordenadas): solo un resumen limpio.
Salida: <raíz del repo>/_site/index.html (lo publica el workflow en GitHub Pages).
"""
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "_site")
CACHE = os.path.join(ROOT, ".estado")          # lo guarda/restaura actions/cache entre ejecuciones
ESTADO = "estado.json"                         # estado cifrado (ajustes + picos) publicado junto al panel


def main():
    email, pw = os.environ.get("DEYE_EMAIL", ""), os.environ.get("DEYE_PASSWORD", "")
    if not email or not pw:
        sys.exit("Faltan los secretos DEYE_EMAIL / DEYE_PASSWORD en Settings -> Secrets and variables -> Actions.")
    sys.path.insert(0, HERE)
    import vault
    with open(os.path.join(HERE, "vault.bin"), "rb") as fh:
        content = vault.unpack(fh.read(), email, pw)
    cfg = content["config"]
    secretos = [str(cfg.get(k) or "") for k in ("appId", "appSecret", "email", "password", "password_sha256",
                                                 "stationId", "deviceSn")]
    secretos.append(os.environ.get("PANEL_DISPATCH_TOKEN", ""))
    secretos = [s for s in secretos if len(s) >= 4]

    def w(name, data):
        with open(os.path.join(HERE, name), "w", encoding="utf-8") as fh:
            fh.write(data)
    w("clave-web.json", json.dumps({"usar_deye": True}))
    if content.get("salt"):
        w("clave-web.salt", content["salt"])

    # ---- estado cifrado: ajustes guardados desde la web + picos de potencia del último año ----
    import ajustes
    import estado
    import lock
    u_web, p_web = lock.load_credentials(cfg)
    key = estado.clave(u_web, p_web, lock._salt(u_web, p_web))    # la misma con la que se abre el panel
    copias, red_ok = [], True
    try:
        with open(os.path.join(CACHE, ESTADO), encoding="utf-8") as fh:
            copias.append(fh.read())
    except OSError:
        pass
    base = estado.pages_base(os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("PAGES_URL", ""))
    if base:
        txt, red_ok = estado.descargar(base + ESTADO)
        copias.append(txt)
    st = estado.mas_reciente(copias, key)
    if st is None:
        if not red_ok and not any(copias):
            sys.exit("ERROR: no se pudo leer el estado anterior (red); no se publica para no perder ajustes ni picos.")
        st = {}
    blob = os.environ.get("AJUSTES", "").strip()
    if blob:
        nuevo = estado.abrir_ajustes(blob, key)
        if nuevo is None:
            print("Ajustes recibidos pero no se pudieron abrir (¿contraseña cambiada?); se ignoran.")
        else:
            try:
                limpio, avisos = ajustes.limpiar(nuevo["ajustes"])
                st["ajustes"] = ajustes.mezclar(st.get("ajustes"), limpio)
                print("OK  Ajustes nuevos guardados" + (f" ({len(avisos)} aviso/s)" if avisos else ""))
            except ajustes.AjusteError as e:
                print(f"Ajustes recibidos con un error ({e}); se ignoran.")
    cfg = ajustes.aplicar(cfg, st.get("ajustes"))
    w("config.json", json.dumps(cfg, ensure_ascii=False))
    w("picos.json", json.dumps(st.get("picos") or {"v": 1, "dias": {}}))

    # curvas de cada 5 min por meses: los completos se publican tal cual; el resto se completa
    def leer_mes(m):
        try:
            with open(os.path.join(CACHE, "c", m + ".json"), encoding="utf-8") as fh:
                return [fh.read()]
        except OSError:
            return [estado.descargar(base + "c/" + m + ".json")[0]] if base else []
    shutil.rmtree(os.path.join(HERE, "curvas"), ignore_errors=True)
    meses_completos = estado.curvas_preparar(st.get("curvas"), leer_mes, key, os.path.join(HERE, "curvas"))

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("DEYE_EMAIL", None); env.pop("DEYE_PASSWORD", None)
    pasos = [("Histórico Deye + clima", ["cli.py", "fetch-history", "--days", "400"]),
             ("Reentreno del modelo", ["cli.py", "train"]),
             ("Panel cifrado", ["snapshot.py", "--web"])]
    for nombre, args in pasos:
        r = subprocess.run([sys.executable] + args, cwd=HERE, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            ult = (r.stderr.strip() or r.stdout.strip() or "sin detalle").splitlines()[-1][:300]
            for s in secretos:
                ult = ult.replace(s, "***")
            ult = re.sub(r"https?://\S+", "<url>", ult)              # las URLs llevan coordenadas / ids
            ult = re.sub(r"-?\d{1,3}\.\d{3,}", "<num>", ult)         # y cualquier coordenada suelta
            sys.exit(f"ERROR en «{nombre}»: {ult}")
        print(f"OK  {nombre}")
        for ln in r.stdout.splitlines():             # solo recuentos y fechas, nunca datos sensibles
            if ln.startswith("INFO curvas:") and not any(x and x in ln for x in secretos):
                print("   " + ln[5:])

    os.makedirs(SITE, exist_ok=True)
    try:
        with open(os.path.join(HERE, "picos.json"), encoding="utf-8") as fh:
            st["picos"] = json.load(fh)
    except (OSError, ValueError):
        pass
    st["curvas"] = estado.curvas_publicar(os.path.join(HERE, "curvas"), meses_completos, key,
                                          [os.path.join(SITE, "c"), os.path.join(CACHE, "c")])
    shutil.rmtree(os.path.join(HERE, "curvas"), ignore_errors=True)
    cv = st.get("curvas") or {}
    pk = (st.get("picos") or {}).get("dias") or {}
    print(f"Datos guardados: curvas de {sum(v.get('n', 0) for v in cv.values())} días en {len(cv)} meses "
          f"({sum(1 for v in cv.values() if v.get('full'))} completos) · picos de {sum(1 for v in pk.values() if 'i' in v)} días")
    sellado = estado.sellar(st, key)
    for s in secretos:
        if s in sellado:
            sys.exit("ERROR: el estado cifrado contendría un dato en claro; no se publica.")
    os.makedirs(CACHE, exist_ok=True)
    for dest in (os.path.join(SITE, ESTADO), os.path.join(CACHE, ESTADO)):
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(sellado)
    with open(os.path.join(HERE, "snapshot-panel.html"), encoding="utf-8") as fh:
        html = fh.read()
    if "Acceso privado" not in html or "__SNAP__" in html:
        sys.exit("ERROR: el panel no salió cifrado; no se publica.")
    with open(os.path.join(SITE, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(html)
    # PWA: manifest, service worker e iconos junto al index
    pwa = os.path.join(HERE, "pwa")
    if os.path.isdir(pwa):
        for f in os.listdir(pwa):
            shutil.copy2(os.path.join(pwa, f), os.path.join(SITE, f))
    print(f"Listo: panel cifrado de {len(html) // 1024} KB preparado para publicar.")


if __name__ == "__main__":
    main()
