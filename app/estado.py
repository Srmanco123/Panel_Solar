"""
Estado que sobrevive entre actualizaciones en la nube: los ajustes guardados desde la web y el
resumen diario de picos de potencia (hasta un año).

GitHub Actions no guarda nada de una ejecución a otra, así que el estado se publica CIFRADO junto al
panel (mismo usuario + contraseña, AES-256-GCM) y además se deja en la caché de Actions. En cada
actualización se abre la copia más reciente, se añade lo nuevo y se vuelve a cifrar.

Formato del archivo:  {"v": 1, "u": <segundos>, "i": iv_b64, "c": cifrado_b64}
("u" va en claro solo para elegir la copia más nueva sin descifrar; no es un dato privado).

Los ajustes que manda la web llegan como base64(iv(12) + AES-GCM(json)) cifrados con la MISMA clave
con la que la persona abrió su panel: solo los puede haber escrito quien conoce la contraseña.
"""
import base64
import gzip
import json
import time

ITER = 600_000


def clave(usuario, contrasena, salt):
    """Clave AES de 32 bytes, igual a la que deriva el navegador al entrar en el panel."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    material = (usuario.strip().lower() + "\n" + contrasena).encode("utf-8")
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(material)


def sellar(estado, key):
    import os
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, gzip.compress(json.dumps(estado, separators=(",", ":")).encode("utf-8"), 9), None)
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return json.dumps({"v": 1, "u": int(time.time()), "i": b64(iv), "c": b64(ct)})


def fecha(texto):
    """Marca de tiempo en claro de un estado cifrado (0 si no se entiende)."""
    try:
        return int(json.loads(texto).get("u") or 0)
    except Exception:
        return 0


def abrir(texto, key):
    """Estado descifrado, o None si no es de esta persona / está dañado."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        o = json.loads(texto)
        raw = AESGCM(key).decrypt(base64.b64decode(o["i"]), base64.b64decode(o["c"]), None)
        e = json.loads(gzip.decompress(raw).decode("utf-8"))
        return e if isinstance(e, dict) else None
    except Exception:
        return None


def mas_reciente(textos, key=None):
    """De varias copias (caché, web publicada...), la más nueva que se pueda abrir (o leer si key=None)."""
    buenas = [t for t in textos if t]
    buenas.sort(key=fecha, reverse=True)
    for t in buenas:
        if key is None:
            return t
        e = abrir(t, key)
        if e is not None:
            return e
    return None


def abrir_ajustes(blob, key):
    """Ajustes enviados desde la web (base64 de iv + cifrado). None si no los cifró esta persona."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        raw = base64.b64decode(blob.strip())
        o = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], None).decode("utf-8"))
        return o if isinstance(o, dict) and isinstance(o.get("ajustes"), dict) else None
    except Exception:
        return None


def pages_base(repo, override=""):
    """URL base del sitio publicado en GitHub Pages."""
    override = (override or "").strip()
    if override:
        return override if override.endswith("/") else override + "/"
    repo = (repo or "").strip()
    if "/" not in repo:
        return None
    owner, name = repo.split("/", 1)
    if name.lower() == owner.lower() + ".github.io":      # página de usuario -> raíz
        return "https://%s.github.io/" % owner
    return "https://%s.github.io/%s/" % (owner, name)


def descargar(url):
    """(contenido, ok): ok=False solo si hubo un fallo de red; un 404 (aún no existe) es ok con None."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url + ("&" if "?" in url else "?") + "t=%d" % time.time(),
                                     headers={"User-Agent": "panel-solar", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8"), True
    except urllib.error.HTTPError as e:
        return None, e.code == 404
    except Exception:
        return None, False


# ---- curvas de cada 5 min, por meses (c/AAAA-MM.json cifrados) ----
def curvas_preparar(idx, leer, key, carpeta):
    """Deja en `carpeta` los meses aún incompletos ya descifrados (para que snapshot.py los complete)
    y devuelve {mes: texto_cifrado} de los meses completos, que se vuelven a publicar tal cual.
    leer(mes) -> lista de copias cifradas de ese mes (caché, web publicada)."""
    import os
    os.makedirs(carpeta, exist_ok=True)
    guardar, out = {}, {}
    for m, info in (idx or {}).items():
        txt = mas_reciente(leer(m))
        if not txt:
            continue                      # no está en ningún sitio: se vuelve a descargar de Deye
        if info.get("full"):
            guardar[m], out[m] = txt, info
            continue
        obj = abrir(txt, key)
        if obj is None:
            continue
        with open(os.path.join(carpeta, m + ".json"), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        out[m] = {"n": len(obj), "full": False}
    with open(os.path.join(carpeta, "_index.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh)
    return guardar


def curvas_publicar(carpeta, guardar, key, destinos):
    """Cifra los meses que se han tocado, copia los completos y devuelve el índice {mes: {n, full}}."""
    import os
    try:
        with open(os.path.join(carpeta, "_index.json"), encoding="utf-8") as fh:
            idx = json.load(fh)
    except (OSError, ValueError):
        idx = {}
    for m in list(idx):
        if m in guardar:
            txt = guardar[m]
        else:
            try:
                with open(os.path.join(carpeta, m + ".json"), encoding="utf-8") as fh:
                    txt = sellar(json.load(fh), key)
            except (OSError, ValueError):
                idx.pop(m)
                continue
        for dest in destinos:
            os.makedirs(dest, exist_ok=True)
            with open(os.path.join(dest, m + ".json"), "w", encoding="utf-8") as fh:
                fh.write(txt)
    return idx
