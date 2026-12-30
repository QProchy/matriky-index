"""Tabulka jmenných rejstříků na jiných webech: ciselniky/indexy-jinde.tsv ze seznamu knih na pmgenealogie.cz.

    python tools/indexy_jinde.py <složka nebo soubory uložených stran> [--nanecisto]
    python tools/indexy_jinde.py --stahni <prázdná složka> [--nanecisto]

Vstupem jsou strany seznamu https://pmgenealogie.cz/SeznamMatrik (?pageIndex=1, 2, …) uložené mimo repozitář: buď celé
jako HTML, nebo tabulka zkopírovaná z prohlížeče jako text se sloupci oddělenými tabulátorem. Vždy patří dovnitř všechny
strany: co v nich není, platí za zmizelé. S --stahni si je nástroj do složky nejdřív uloží sám, jednu za 10 s; jednou za
čtvrt roku ho tak pouští workflow rejstriky-jinde.yml, častěji to není potřeba. Záznamy z rejstříků nestahuje.

Nové knihy přidá, změněné přepíše, zmizelé vypíše a z tabulky vyřadí. Zmizí-li víc než MEZ_UBYTKU řádků, nezapíše nic,
protože nejspíš chybí některá strana. Kniha indexu (sloupec kniha) se doplní, když sedí archiv, signatura a k tomu obec
nebo roky; kde sedí jen část, nástroj dvojici vypíše a sloupec doplní člověk. Vyplněný sloupec zůstává.

Odkaz vede do jejich hledání podle signatury, a to hledá podřetězec: „216“ najde i 12161. Proto jsou v odkazu i roky
a k řádkům, kde ani ty cizí knihu nevyloučí, dopíše nástroj upozornění do poznámky (poznamky). Formát tabulky popisuje
docs/FORMAT.md, hlídá ho tools/kontrola.py.
"""
import argparse
import collections
import csv
import datetime
import re
import sys
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tsv  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
TABULKA = REPO / "ciselniky" / "indexy-jinde.tsv"
SLOUPCE = ("zdroj", "archiv", "puvodce", "signatura", "typ", "roky", "rozsah", "url", "kniha", "zmeneno", "poznamka")
ZDROJ = "pmgenealogie.cz"
SEZNAM = "https://pmgenealogie.cz/SeznamMatrik"
MEZ_UBYTKU = 0.05
NEJVIC_STRAN = 60  # pojistka proti nekonečnému listování; seznam má 12 stran po 100 řádcích
NEJVIC_CIZICH = 3  # tolik cizích knih poznámka vyjmenuje, zbytek jen spočítá
TYPY = {"Narození": "N", "Oddaní": "O", "Zemřelí": "Z"}
STRANKY = {"N": "Birth", "O": "Marriage", "Z": "Death"}
ARCHIVY = {"MZA": "mza", "SOA P": "soapraha", "SOA HK": "vca", "ZAO": "zaopava", "SOA L": "soalitomerice",
           "SOA T": "soatrebon", "AHMP": "ahmp"}
# Tvar signatury „51-5“ a „R18-11“ má jen SOA Zámrsk, i když seznam u knihy uvádí jiný archiv.
SIGNATURA_VCA = re.compile(r"R?\d+-\d+")
# Tady signaturu knihy určuje archiv sám (číslo v adrese, úřední název), jinde ji nástroj čte z volného textu.
PRESNA_SIGNATURA = ("soapraha", "soatrebon", "vca")
CAST = re.compile(r"\s*\(pouze část\)")


# --- uložené strany -------------------------------------------------------------------------------------------------

class Tabulka(HTMLParser):
    """Řádky tabulek stránky jako seznamy textů buněk."""

    def __init__(self):
        super().__init__()
        self.radky, self.bunka = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.radky.append([])
        elif tag == "td" and self.radky:
            self.bunka = []

    def handle_endtag(self, tag):
        if tag == "td" and self.bunka is not None:
            self.radky[-1].append("".join(self.bunka))
            self.bunka = None

    def handle_data(self, data):
        if self.bunka is not None:
            self.bunka.append(data)


def cti_stranu(text):
    """Řádky seznamu z jedné uložené strany: [[původce, signatura, rozsah, typ, archiv, datum změny]]."""
    if "<table" in text.lower():
        p = Tabulka()
        p.feed(text)
        radky = p.radky
    else:
        radky = [r.split("\t") for r in text.splitlines()]
    radky = [[" ".join(b.split()) for b in r[:6]] for r in radky]
    return [r for r in radky if len(r) == 6 and r[3] in TYPY]


def stahni(slozka):
    """Uloží do prázdné složky všechny strany seznamu. Konec pozná podle vypnutého odkazu na další stranu, ne podle
    prázdné strany: tou by se mohla tvářit i chybová stránka uprostřed."""
    # Až tady: kontrola.py a web.py modul načítají i tam, kde tools/scan není.
    sys.path.append(str(Path(__file__).resolve().parent / "scan"))
    import slusne
    slozka.mkdir(parents=True, exist_ok=True)
    if any(slozka.iterdir()):
        raise ValueError(f"složka {slozka} není prázdná")
    for n in range(1, NEJVIC_STRAN + 1):
        with slusne.urlopen(f"{SEZNAM}?pageIndex={n}") as odpoved:
            text = odpoved.read().decode("utf-8")
        dalsi = re.search(rf"<a\b[^>]*\bpageIndex={n + 1}\b[^>]*>", text)
        if not dalsi or not cti_stranu(text):
            raise ValueError(f"strana {n} nevypadá jako seznam knih")
        (slozka / f"strana-{n:02}.html").write_text(text, encoding="utf-8")
        if re.search(r"\bdisabled\b", dalsi[0]):
            return
    raise ValueError(f"seznam má víc než {NEJVIC_STRAN} stran")


def radek_seznamu(r):
    """Řádek seznamu jako řádek tabulky, zatím bez knihy, odkazu a poznámky."""
    puvodce, signatura, rozsah, typ, archiv, zmeneno = r
    if archiv not in ARCHIVY:
        raise ValueError(f"neznámý archiv „{archiv}“ ({puvodce} {signatura}); doplňte ho do ARCHIVY")
    leta = re.findall(r"\d{4}", rozsah)
    if not leta or len(leta) > 2:
        raise ValueError(f"nečitelné roky „{rozsah}“ ({puvodce} {signatura})")
    d = re.fullmatch(r"(\d\d)[./](\d\d)[./](\d{4})", zmeneno)
    if not d:
        raise ValueError(f"nečitelné datum změny „{zmeneno}“ ({puvodce} {signatura})")
    return {"zdroj": ZDROJ, "archiv": "vca" if SIGNATURA_VCA.fullmatch(signatura) else ARCHIVY[archiv],
            "puvodce": CAST.sub("", puvodce), "signatura": signatura, "typ": TYPY[typ],
            "roky": "–".join(dict.fromkeys(leta)), "rozsah": "část" if CAST.search(puvodce) else "celá", "url": "",
            "kniha": "", "zmeneno": datetime.date(int(d[3]), int(d[2]), int(d[1])).isoformat(), "poznamka": ""}


def nacti_strany(soubory):
    """Řádky všech uložených stran; tutéž knihu, typ a roky seznam občas uvádí dvakrát, platí novější změna."""
    radky, pocty = {}, []
    for s in soubory:
        strana = cti_stranu(s.read_text(encoding="utf-8-sig"))
        if not strana:
            raise ValueError(f"{s}: žádný řádek seznamu")
        pocty.append(len(strana))
        for r in map(radek_seznamu, strana):
            klic = (*klic_knihy(r), r["roky"])
            if klic not in radky or radky[klic]["zmeneno"] < r["zmeneno"]:
                radky[klic] = r
    return list(radky.values()), pocty


# --- odkazy a upozornění ----------------------------------------------------------------------------------------------

def bez_diakritiky(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def klic_signatury(s):
    return re.sub(r"[\s.]+", "", bez_diakritiky(str(s)))


def klic_knihy(r):
    return r["archiv"], r["puvodce"], r["signatura"], r["typ"]


def rozpeti(roky):
    leta = [int(x) for x in re.findall(r"\d{4}", roky or "")]
    return (leta[0], leta[-1]) if leta else None


def prekryv(a, b):
    return a[0] <= b[1] and b[0] <= a[1]


def odkaz(r, s_roky=True):
    """Hledání rejstříku podle signatury a let."""
    od, do = rozpeti(r["roky"])
    return (f"https://{ZDROJ}/{STRANKY[r['typ']]}?SearchString6={quote(r['signatura'], safe='/')}"
            + (f"&SearchString4={od}&SearchString5={do}" if s_roky else ""))


def spatne_roky(r, radky):
    """Proč roky řádku nemohou platit, nebo prázdný text.

    Roky pozpátku, nebo signatura s týmiž roky jako jiná signatura téhož původce, zatímco sama má v dalším řádku roky
    jiné (Bezno: zemřelí 1734–1773 pod 4026, narození a oddaní 1734–1773 pod 4027 a 1697–1733 pod 4026)."""
    od, do = rozpeti(r["roky"])
    if od > do:
        return f"roky {r['roky']} má seznam zjevně chybně"
    stejne = [x for x in radky if (x["archiv"], x["puvodce"]) == (r["archiv"], r["puvodce"])]
    if not any(klic_knihy(x) == klic_knihy(r) and x["roky"] != r["roky"] for x in stejne):
        return ""
    jine_typy = [x for x in stejne if x["typ"] != r["typ"]]
    if any(x["signatura"] == r["signatura"] and x["roky"] == r["roky"] for x in jine_typy):
        return ""
    patri = {x["signatura"] for x in jine_typy if x["roky"] == r["roky"]}
    return f"roky {r['roky']} patří podle ostatních typů signatuře {', '.join(sorted(patri))}" if patri else ""


def cizi_knihy(r, radky, s_roky):
    """Jiné knihy seznamu, jejichž zápisy odkaz řádku najde taky: [(původce, signatura)]."""
    hledane, leta = r["signatura"].lower(), rozpeti(r["roky"])
    out = {(x["puvodce"], x["signatura"]) for x in radky
           if x["typ"] == r["typ"] and klic_knihy(x) != klic_knihy(r) and hledane in x["signatura"].lower()
           and (not s_roky or prekryv(leta, sorted(rozpeti(x["roky"]))))}
    return sorted(out, key=lambda x: (x[1] != r["signatura"], x))


def dopln_odkazy(radky):
    """Sloupce url a poznamka; poznámka vzniká jen z tabulky, ručně se nepíše."""
    for r in radky:
        chyba = spatne_roky(r, radky)
        r["url"] = odkaz(r, s_roky=not chyba)
        cizi = cizi_knihy(r, radky, s_roky=not chyba)
        pozn = [f"{chyba}, odkaz je proto bez let"] if chyba else []
        if cizi:
            navic = len(cizi) - NEJVIC_CIZICH
            pozn.append("odkaz najde i zápisy jiných knih: " + ", ".join(f"{p} {s}" for p, s in cizi[:NEJVIC_CIZICH])
                        + (f" a dalších {navic}" if navic > 0 else ""))
        r["poznamka"] = "; ".join(pozn)


# --- naše knihy -------------------------------------------------------------------------------------------------------

def signatury_knihy(archiv, kniha, meta):
    """Klíče signatur (klic_signatury), pod kterými může být kniha v seznamu; obsah zmiňuje i jiné knihy, nečte se."""
    nazev = str(meta.get("nazev") or "")
    s = {str(meta["signatura"])} if meta.get("signatura") else set()
    if archiv in ("soapraha", "soatrebon"):
        s.add(kniha)  # seznam uvádí číslo knihy v badatelně archivu
    elif archiv == "mza":
        s |= {m[1] for m in re.finditer(r"(?:knih[ay]|kn\.|matrik[ay]|sign(?:atura|\.)?|č\.)\s*(?:č\.|č)?\s*"
                                        r"(\d{1,5}[a-z]?|opis\s?\d+)\b", nazev, re.I)}
        s |= {f"opis{m[1]}" for m in re.finditer(r"\bopis\s?(\d+)", nazev)}
        # Holé číslo v názvu, které není rok ani číslo stránky archivu („detail 6599“).
        s |= {m[1] for m in re.finditer(r"(?<![\d–/-])(\d{3,5}[a-z]?)(?![\d–/-])", nazev)
              if not re.fullmatch(r"1[5-9]\d\d", m[1])
              and not re.search(r"(detail|id|sn\.|str\.|=)\s*$", nazev[:m.start()])}
    elif archiv == "vca":
        s |= {m[1] for m in re.finditer(r"sign\.?:?\s*([^,(–\"]+?)\s*(?:[,(–\"]|$)", nazev)}
    elif archiv in ("zaopava", "soalitomerice"):
        s |= {m[1] for m in re.finditer(r"\b([A-ZČŘŠŽĚ][A-Za-zčřšžě]{0,3}\s?[IVXL]+\s?\d+[a-z]?|L\s?\d+/\d+)", nazev)}
        s |= {m[1] for m in re.finditer(r"inv\.?\s*č\.?\s*(\d+)", nazev)}
    return {klic_signatury(x) for x in s}


def nase_knihy(repo=REPO):
    """[(id, klíče signatur, meta)] knih indexu v archivech seznamu."""
    import yaml
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    out = []
    for archiv in sorted(set(ARCHIVY.values())):
        for p in sorted((repo / "knihy" / archiv).glob("*/kniha.yaml")):
            meta = yaml.load(p.read_text(encoding="utf-8"), Loader=loader) or {}
            out.append((f"{archiv}/{p.parent.name}", signatury_knihy(archiv, p.parent.name, meta), meta))
    return out


def shoda(r, meta):
    """(obec sedí, roky stejné, roky se kryjí nebo chybí) u řádku seznamu a knihy indexu."""
    def slova(t):
        return " " + re.sub(r"[^a-z0-9]+", " ", bez_diakritiky(t)).strip()
    popis = slova(" ".join(str(meta.get(p) or "") for p in ("nazev", "farnost", "obsah")))
    mista = [slova(m) for m in re.split(r"[(),]| - ", r["puvodce"])]
    # Poslední písmeno obce se vynechá, popis ji mívá skloňovanou.
    obec = any((m if len(m) < 7 else m[:-1]) in popis for m in mista if len(m) > 3)
    leta = [[int(x) for x in re.findall(r"(?<!\d)1[5-9]\d\d(?!\d)", str(meta.get(p) or ""))] for p in ("roky", "nazev")]
    leta = [(min(x), max(x)) for x in leta if x]
    od, do = rozpeti(r["roky"])
    return (obec, any(abs(a - od) <= 1 and abs(b - do) <= 1 for a, b in leta),
            not leta or any(prekryv((od, do), x) for x in leta))


def dopln_knihy(radky, knihy):
    """Doplní prázdný sloupec kniha; vrátí (nově spárované řádky, dvojice k ručnímu posouzení).

    K posouzení jsou i knihy bez signatury téhož druhu (číslo, nebo písmena s číslem), u kterých sedí obec i roky."""
    podle_signatury, podle_archivu = collections.defaultdict(list), collections.defaultdict(list)
    for i, signatury, meta in knihy:
        archiv = i.split("/")[0]
        podle_archivu[archiv].append((i, {s.isdigit() for s in signatury}, meta))
        for s in signatury:
            podle_signatury[archiv, s].append((i, meta))
    nove, nejasne = [], []
    for r in radky:
        if r["kniha"]:
            continue
        s = klic_signatury(r["signatura"])
        kandidati = [(i, *shoda(r, m)) for i, m in podle_signatury[r["archiv"], s]]
        jiste = [i for i, obec, stejne, kryji in kandidati
                 if kryji and (obec or stejne or r["archiv"] in PRESNA_SIGNATURA)]
        if len(jiste) == 1 and not spatne_roky(r, radky):
            r["kniha"] = jiste[0]
            nove.append(r)
            continue
        if not kandidati and r["archiv"] not in PRESNA_SIGNATURA:
            kandidati = [(i,) for i, druhy, m in podle_archivu[r["archiv"]]
                         if s.isdigit() not in druhy and all(shoda(r, m)[:2])]
        if kandidati:
            nejasne.append((r, [k[0] for k in kandidati]))
    return nove, nejasne


# --- tabulka ----------------------------------------------------------------------------------------------------------

def nacti(cesta=TABULKA):
    return tsv.slovniky(cesta) if cesta.exists() else []


def razeni(r):
    signatura = [(0, int(c), "") if c.isdigit() else (1, 0, c) for c in re.findall(r"\d+|\D+", r["signatura"])]
    return r["archiv"], bez_diakritiky(r["puvodce"]), r["puvodce"], signatura, "NOZ".index(r["typ"]), r["roky"]


def uloz(radky, cesta=TABULKA):
    with open(cesta, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, SLOUPCE, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(radky, key=razeni))


def spoj(stare, nove):
    """Převezme z tabulky sloupec kniha. Vrátí (přidané, [(starý, nový)] změněné, zmizelé).

    Řádky téže knihy a typu se párují nejdřív podle let, zbylé v pořadí, aby oprava let byla změna, ne nový řádek."""
    zasoba = collections.defaultdict(list)
    for r in stare:
        zasoba[klic_knihy(r)].append(r)
    pridane, dvojice = [], []
    for r in sorted(nove, key=lambda r: not any(x["roky"] == r["roky"] for x in zasoba[klic_knihy(r)])):
        z = zasoba[klic_knihy(r)]
        if not z:
            pridane.append(r)
            continue
        stary = z.pop(next((i for i, x in enumerate(z) if x["roky"] == r["roky"]), 0))
        r["kniha"] = stary["kniha"]
        dvojice.append((stary, r))
    return pridane, dvojice, [r for z in zasoba.values() for r in z]


def indexy_knih(cesta=TABULKA):
    """{kniha: [položky ve tvaru pole indexovano z kniha.yaml]} pro web a nástroje."""
    out = collections.defaultdict(list)
    for r in nacti(cesta):
        if r["kniha"]:
            out[r["kniha"]].append({"kde": r["zdroj"], **{p: r[p] for p in ("url", "typ", "roky", "rozsah", "poznamka")
                                                          if r[p]}})
    return out


def klic_odkazu(url):
    """Čím se pozná týž rejstřík: u hledání na pmgenealogie.cz typ a signatura bez let, jinak celá adresa."""
    u = urlsplit(str(url).strip())
    if u.netloc.lower().removeprefix("www.") == ZDROJ:
        dotaz = {k.lower(): v for k, v in parse_qsl(u.query)}
        if s := dotaz.get("searchstring6"):
            return u.path.strip("/").lower(), klic_signatury(s)
    return str(url).strip()


def vsechny_indexy(rucni, z_tabulky):
    """Položky z kniha.yaml a za nimi ty z tabulky, na které ruční položka ještě neodkazuje."""
    mame = {klic_odkazu(e.get("url") or "") for e in rucni}
    return [*rucni, *(e for e in z_tabulky if klic_odkazu(e["url"]) not in mame)]


def popis(r):
    return f"{r['archiv']} {r['puvodce']} {r['signatura']} {r['typ']} {r['roky']}"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("strany", nargs="+", type=Path, help="složka s uloženými stranami, nebo soubory")
    ap.add_argument("--stahni", action="store_true", help="strany nejdřív stáhnout do zadané prázdné složky")
    ap.add_argument("--nanecisto", action="store_true", help="jen vypsat, co by se změnilo")
    a = ap.parse_args()
    if a.stahni:
        if len(a.strany) != 1:
            ap.error("--stahni chce jednu složku")
        try:
            stahni(a.strany[0])
        except (ValueError, OSError, RuntimeError) as e:  # RuntimeError: server zablokovaný ve slusne.py
            sys.exit(f"Nic nezapsáno, seznam se nestáhl: {e}")
    soubory = [s for p in a.strany for s in (sorted(x for x in p.iterdir() if x.is_file()) if p.is_dir() else [p])]
    try:
        radky, pocty = nacti_strany(soubory)
    except ValueError as e:
        sys.exit(f"Nic nezapsáno: {e}")
    print(f"stran {len(pocty)}, řádků {sum(pocty)}, bez opakovaných {len(radky)}")
    if len(pocty) > 1 and min(pocty) == max(pocty):
        print("POZOR: všechny strany jsou stejně dlouhé, nechybí poslední?")

    stare = nacti(TABULKA)
    pridane, dvojice, zmizele = spoj(stare, radky)
    nove, nejasne = dopln_knihy(radky, nase_knihy(REPO))
    dopln_odkazy(radky)
    zmenene = [(s, r) for s, r in dvojice if any((s[p] or "") != r[p] for p in SLOUPCE)]
    if stare:
        for r in pridane:
            print("přidáno:", popis(r))
        for s, r in zmenene:
            print("změněno:", popis(r), "|", "; ".join(f"{p}: {s[p]} → {r[p]}" for p in SLOUPCE if (s[p] or "") != r[p]))
    for r in zmizele:
        print("ZMIZELO:", popis(r), f"(naše kniha {r['kniha']})" if r["kniha"] else "")
    for r in nove:
        print("naše kniha:", popis(r), "=", r["kniha"])
    for r, kandidati in nejasne:
        print("k posouzení:", popis(r), "?", ", ".join(kandidati))
    s_knihou = [r for r in radky if r["kniha"]]
    signatury = collections.defaultdict(set)
    for r in s_knihou:
        signatury[r["kniha"]].add(r["signatura"])
    for kniha, s in sorted(signatury.items()):
        if len(s) > 1:
            print("POZOR:", kniha, "má v tabulce víc signatur:", ", ".join(sorted(s)))
    print(f"přidáno {len(pridane)}, změněno {len(zmenene)}, zmizelo {len(zmizele)}; v tabulce {len(radky)} řádků, "
          f"z toho {len(s_knihou)} u {len({r['kniha'] for r in s_knihou})} našich knih, "
          f"s poznámkou {sum(1 for r in radky if r['poznamka'])}")
    if len(zmizele) > MEZ_UBYTKU * len(stare):
        sys.exit(f"Nic nezapsáno: zmizelo {len(zmizele)} z {len(stare)} řádků. Jsou uložené všechny strany {SEZNAM}?")
    if a.nanecisto:
        print("nanečisto, nic nezapsáno")
        return
    uloz(radky, TABULKA)
    print(f"zapsáno do {TABULKA.relative_to(REPO).as_posix()}")


if __name__ == "__main__":
    main()
