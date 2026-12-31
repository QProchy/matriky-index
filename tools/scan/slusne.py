"""Slušné tempo vůči archivům: sdílený limit dotazů na jeden server pro všechny skripty i souběžné procesy.

    import slusne
    data = slusne.urlopen(url_nebo_request, druh="obrazek", timeout=120).read()   # urllib
    r = slusne.get(url, druh="stranka", params=..., timeout=60)                  # requests
    slusne.pockej(url, druh="stranka")                                            # před vlastním voláním (curl)
    slusne.hlas(url, status)                                                      # po odpovědi s HTTP stavem

    python slusne.py stav          # stav limitů a blokací
    python slusne.py odblokuj <server>
    python slusne.py zablokuj <server> <hodin>   # dobrovolná pauza, např. když archiv nestíhá
    python slusne.py mezipamet [smaz <dní>]      # velikost mezipaměti obrázků; smazat starší než <dní>

Limity: stránky, hledání a API 1 dotaz za 2 s, obrázky, dlaždice a čtení zipu 5 za 1 s; přetížené archivy mají
přísnější limit v POMALE. Po 429 nebo 503 je server
30 minut zablokovaný pro všechny procesy: pockej() pak vyhodí Zablokovano a nic se znovu nezkouší. Po třech
nepovedených spojeních za sebou (server odmítá nebo neodpovídá) je odstavený na 10 minut. Archivy za dávky
rychlých dotazů blokují IP adresu, proto musí každé stahování jít přes tento modul.

Obrázky (druh "obrazek", celý soubor bez Range) stažené přes urlopen se ukládají do mezipaměti společné pro všechny
skripty a sezení (~/.cache/rodokmen-snimky, jinde SLUSNE_MEZIPAMET); stejná adresa se podruhé ze serveru nestahuje.
Kdo stahuje jinak (zip po částech v rzip.py, HTTP/2 v mza.py), volá z_mezipameti() a do_mezipameti() sám. Mezipaměť se
sama nemaže. SLUSNE_BEZ_MEZIPAMETI=1 ji vypne.

Serverům v MEZILEHLE, které neposílají mezilehlý certifikát svého vydavatele, ho urlopen a get doplní ze složky
certifikaty/. Ověřuje se i u nich celý řetěz až ke kořeni a jméno serveru.
"""
import functools
import hashlib
import io
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INTERVAL = {"stranka": 2.0, "obrazek": 0.2}
# Acta Publica (MZA) na přelomu 10/11 2026 přestala odpovídat řadě badatelů; obrázky z jejího iipsrv jsou celé snímky,
# ne dlaždice, takže i 1 za 2 s je pro ni znát.
POMALE = {"www.mza.cz": {"stranka": 5.0, "obrazek": 2.0},
          # eBadatelna SOA Praha: každý snímek je stránka prohlížeče a obrázek; aspoň 15 s na snímek
          "ebadatelna.soapraha.cz": {"stranka": 15.0, "obrazek": 2.0},
          # Web dobrovolníků na malém hostingu; stahuje se z něj jen seznam rejstříků (tools/indexy_jinde.py)
          "pmgenealogie.cz": {"stranka": 10.0, "obrazek": 10.0}}
BLOKACE = 30 * 60
SELHANI, PAUZA_SELHANI = 3, 10 * 60
STAV = Path(os.environ.get("SLUSNE_STAV", Path.home() / ".cache" / "rodokmen-slusne"))
MEZIPAMET = Path(os.environ.get("SLUSNE_MEZIPAMET", Path.home() / ".cache" / "rodokmen-snimky"))
# Do mezipaměti jen opravdové obrázky; chybová stránka se stavem 200 se neuloží.
OBRAZEK = (b"\xff\xd8", b"\x89PNG", b"II*\x00", b"MM\x00*", b"GIF8", b"RIFF")
UA = "Mozilla/5.0 (rodokmen)"
MEZILEHLE = {"www.portafontium.eu": "geant-tls-rsa-1.pem"}
CERTIFIKATY = Path(__file__).resolve().parent / "certifikaty"


class Zablokovano(RuntimeError):
    pass


def _host(url):
    if isinstance(url, urllib.request.Request):
        url = url.full_url
    return urllib.parse.urlsplit(url).hostname or "?"


class _Zamek:
    def __init__(self, host):
        STAV.mkdir(parents=True, exist_ok=True)
        self.path = STAV / f"{host}.lock"

    def __enter__(self):
        self.f = open(self.path, "a+b")
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    time.sleep(0.05)
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if os.name == "nt":
            import msvcrt
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        self.f.close()


def _cti(host):
    p = STAV / f"{host}.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def _zapis(host, st):
    (STAV / f"{host}.json").write_text(json.dumps(st))


def pockej(url, druh="stranka"):
    """Počká na volné místo pro dotaz na server; u zablokovaného serveru vyhodí Zablokovano."""
    host = _host(url)
    with _Zamek(host):
        st, now = _cti(host), time.time()
        if st.get("blokovano_do", 0) > now:
            raise Zablokovano(f"{host} zablokován do {time.strftime('%H:%M', time.localtime(st['blokovano_do']))}"
                              f" (HTTP {st.get('duvod')})")
        slot = max(now, st.get(druh, 0))
        st[druh] = slot + POMALE.get(host, INTERVAL)[druh]
        _zapis(host, st)
    if slot > now:
        time.sleep(slot - now)


def hlas(url, status):
    """Zaznamená odpověď; 429 a 503 zablokují server na 30 minut. status None = spojení selhalo (odmítnuto, vypršelo):
    po třetím selhání za sebou se server odstaví na 10 minut, ať se do nedostupného webu nebuší dál."""
    host = _host(url)
    with _Zamek(host):
        st = _cti(host)
        if status in (429, 503):
            st.update(blokovano_do=time.time() + BLOKACE, duvod=status)
        elif status is None:
            st["selhani"] = st.get("selhani", 0) + 1
            if st["selhani"] >= SELHANI:
                st.update(blokovano_do=time.time() + PAUZA_SELHANI, duvod="nedostupný", selhani=0)
        elif st.get("selhani"):
            st["selhani"] = 0
        else:
            return
        _zapis(host, st)


@functools.lru_cache(maxsize=None)
def _ssl_kontext(host):
    """Ověřování s doplněným mezilehlým certifikátem; None = výchozí."""
    if host not in MEZILEHLE:
        return None
    kontext = ssl.create_default_context()
    try:
        import certifi
        kontext.load_verify_locations(certifi.where())  # úložiště Windows nemusí kořen obsahovat
    except ImportError:
        pass
    kontext.load_verify_locations(CERTIFIKATY / MEZILEHLE[host])
    # Python 3.13+ by jinak uznal řetěz končící už mezilehlým certifikátem, bez kořene.
    kontext.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    return kontext


def _soubor(klic, pripona=""):
    return MEZIPAMET / _host(klic) / (hashlib.sha1(klic.encode("utf-8")).hexdigest() + pripona)


def _bez_mezipameti():
    return os.environ.get("SLUSNE_BEZ_MEZIPAMETI") == "1"


def z_mezipameti(klic, pripona=""):
    """Uložená data, nebo None. Klíč je adresa obrázku, u souboru ze zipu <adresa zipu>#<jméno souboru>."""
    if _bez_mezipameti():
        return None
    try:
        return _soubor(klic, pripona).read_bytes()
    except FileNotFoundError:
        return None


def do_mezipameti(klic, data, pripona=""):
    """Uloží stažený obrázek; s příponou jiná data (seznam souborů zipu)."""
    if _bez_mezipameti() or not (pripona or data.startswith(OBRAZEK)):
        return
    soubor = _soubor(klic, pripona)
    soubor.parent.mkdir(parents=True, exist_ok=True)
    docasny = soubor.with_name(f"{soubor.name}.{os.getpid()}.tmp")
    docasny.write_bytes(data)
    docasny.replace(soubor)


class _Ulozeny(io.BytesIO):
    """Odpověď z mezipaměti; volající z ní čtou jen read(), status a with jako u urllib."""
    status = 200
    headers = {}

    def getcode(self):
        return 200


def urlopen(req, druh="stranka", timeout=120, opener=None):
    """urllib.request.urlopen (nebo opener.open) s čekáním na limit a hlášením odpovědi; obrázky přes mezipaměť."""
    if isinstance(req, str):
        req = urllib.request.Request(req)
    if not req.has_header("User-agent"):
        req.add_header("User-Agent", UA)
    ulozit = druh == "obrazek" and req.get_method() == "GET" and not req.has_header("Range") and not _bez_mezipameti()
    ulozeny = z_mezipameti(req.full_url) if ulozit else None
    if ulozeny is not None:
        return _Ulozeny(ulozeny)
    pockej(req, druh)
    try:
        if opener:
            r = opener.open(req, timeout=timeout)
        else:
            r = urllib.request.urlopen(req, timeout=timeout, context=_ssl_kontext(_host(req)))
    except urllib.error.HTTPError as e:
        hlas(req, e.code)
        raise
    except (urllib.error.URLError, OSError):
        hlas(req, None)
        raise
    hlas(req, r.status)
    if not ulozit or r.status != 200:
        return r
    data = r.read()
    do_mezipameti(req.full_url, data)
    return _Ulozeny(data)


def _relace(url, kontext):
    """requests.Session s vlastním ověřováním jen pro server dané adresy."""
    import requests

    class Adapter(requests.adapters.HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            super().init_poolmanager(*args, ssl_context=kontext, **kwargs)

    relace = requests.Session()
    relace.mount(f"https://{urllib.parse.urlsplit(url).netloc}/", Adapter())
    return relace


def get(url, druh="stranka", **kw):
    """requests.get s čekáním na limit a hlášením odpovědi."""
    import requests
    kw.setdefault("headers", {}).setdefault("User-Agent", UA)
    kontext = _ssl_kontext(_host(url))
    pockej(url, druh)
    try:
        if kontext is None:
            r = requests.get(url, **kw)
        else:
            with _relace(url, kontext) as relace:
                r = relace.get(url, **kw)
    except requests.exceptions.RequestException:
        hlas(url, None)
        raise
    hlas(url, r.status_code)
    return r


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["stav"]:
        now = time.time()
        for p in sorted(STAV.glob("*.json")):
            st = json.loads(p.read_text())
            blok = st.get("blokovano_do", 0)
            print(p.stem, f"ZABLOKOVÁN ještě {int((blok - now) / 60)} min (HTTP {st.get('duvod')})" if blok > now else "ok")
    elif sys.argv[1:2] == ["odblokuj"] and len(sys.argv) > 2:
        with _Zamek(sys.argv[2]):
            st = _cti(sys.argv[2])
            st.pop("blokovano_do", None)
            _zapis(sys.argv[2], st)
        print("odblokováno", sys.argv[2])
    elif sys.argv[1:2] == ["zablokuj"] and len(sys.argv) > 3:
        with _Zamek(sys.argv[2]):
            st = _cti(sys.argv[2])
            st.update(blokovano_do=time.time() + float(sys.argv[3]) * 3600, duvod="ručně")
            _zapis(sys.argv[2], st)
        print("zablokováno", sys.argv[2], "na", sys.argv[3], "h")
    elif sys.argv[1:2] == ["mezipamet"]:
        soubory = [p for p in MEZIPAMET.glob("*/*") if p.is_file() and not p.suffix]
        if sys.argv[2:3] == ["smaz"] and len(sys.argv) > 3:
            hranice = time.time() - float(sys.argv[3]) * 86400
            stare = [p for p in soubory if p.stat().st_mtime < hranice]
            for p in stare:
                p.unlink()
            print(f"smazáno {len(stare)} obrázků starších než {sys.argv[3]} dní")
            soubory = [p for p in soubory if p not in stare]
        po_serverech = {}
        for p in soubory:
            n, b = po_serverech.get(p.parent.name, (0, 0))
            po_serverech[p.parent.name] = (n + 1, b + p.stat().st_size)
        for host, (n, b) in sorted(po_serverech.items()):
            print(f"{host}: {n} obrázků, {b / 2**20:.0f} MB")
        print(f"{MEZIPAMET}: celkem {len(soubory)} obrázků, {sum(b for _, b in po_serverech.values()) / 2**20:.0f} MB")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
