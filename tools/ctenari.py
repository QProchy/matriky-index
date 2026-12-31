"""Čtenáři zápisů, které ve sloupci cetl (u přepsaných řádků prepsal) jméno nemají: ciselniky/ctenari.tsv.

    python tools/ctenari.py [--nanecisto] [--repo pe-pan/matriky-index]

Bez jména je zápis, u kterého stojí jen model a datum. Číselník k dvojici kniha a hodnota cetl říká „Neuvedeno“, u zápisů
ze sběrné schránky Mapy matrik „Mapa matrik“. Účet na GitHubu se do něj sám nedostane: plugin do-indexu slibuje, že bez
jména se uvede jen model. Dvojice, která v číselníku není, patří správci indexu.

Čí zápis je, říká historie gitu: větev pull requestu, kterým přišel, patří jeho účtu, u formuláře na GitHubu platí autor
issue (zjistí se přes gh).

Do řádků knih se jméno nedopisuje: plugin i schránka poznají už odeslaný zápis podle cetl a poslali by ho znovu.
Existující řádky číselníku se nemění, jen se vyřadí ty, které v knihách už žádný zápis nemají. Kdo chce mít u zápisů bez
jména svoje jméno, tomu se přepíše ručně ve všech jeho řádcích; další zápisy téhož účtu ho pak dostanou samy.
Potřebuje celou historii gitu.
"""
import argparse
import collections
import csv
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cteni import CTENARI, MAPA, NEUVEDENO, bez_jmena  # noqa: E402
import tsv  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
HLAVICKA = ["kniha", "cetl", "ctenar"]
# Soubor knihy → sloupec, který říká, kdo četl.
SOUBORY = {"precteno.tsv": "cetl", "prepisy-radku.tsv": "prepsal"}
SLOUCENI = re.compile(r"Merge pull request #\d+ from ([^/\s]+)/(\S+)")
VETEV_ISSUE = re.compile(r"cteni-issue-(\d+)")
SCHRANKA = "schranka-"


def git(*prikaz):
    return subprocess.run(["git", "-C", str(REPO), *prikaz], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def puvod_commitu(vypis):
    """{commit: (účet, větev)} commitů, které do main přišly pull requestem. `vypis` je git log --topo-order
    --format=%H%x09%P%x09%s větve main. Commity mimo pull request v něm nejsou."""
    rodice, predmet, poradi = {}, {}, []
    for radek in vypis.splitlines():
        h, p, s = radek.split("\t", 2)
        rodice[h], predmet[h] = p.split(), s
        poradi.append(h)
    hlavni, h = [], poradi[0] if poradi else None
    while h:
        hlavni.append(h)
        h = rodice[h][0] if rodice[h] else None
    videno, puvod = set(hlavni), {}
    for h in reversed(hlavni):
        m = SLOUCENI.match(predmet[h])
        zasobnik = rodice[h][1:]
        while zasobnik:
            c = zasobnik.pop()
            if c in videno:
                continue
            videno.add(c)
            if m:
                puvod[c] = (m[1], m[2])
            zasobnik += rodice[c]
    return puvod


def pridane_radky():
    """(commit, autor, kniha, soubor, pole řádku) všech řádků, které kdy do tabulek přibyly, od nejstaršího commitu."""
    p = subprocess.Popen(["git", "-C", str(REPO), "log", "--no-merges", "--reverse", "--format=%x01%H%x09%an", "-p", "-U0",
                          "--no-color", "--no-renames", "--", *(f"knihy/*/*/{s}" for s in SOUBORY)], stdout=subprocess.PIPE)
    commit = autor = kniha = soubor = None
    for b in p.stdout:
        if b.startswith(b"\x01"):
            commit, autor = b[1:].decode("utf-8", "replace").rstrip("\n").split("\t", 1)
        elif b.startswith(b"+++ b/"):
            _, archiv, k, soubor = b[6:].decode("utf-8", "replace").rstrip().split("/", 3)
            kniha = f"{archiv}/{k}"
        elif b.startswith(b"+") and not b.startswith(b"+++ "):
            yield commit, autor, kniha, soubor, [tsv.pole(x) for x in b[1:].decode("utf-8", "replace").rstrip("\r\n").split("\t")]
    if p.wait():
        sys.exit("git log skončil chybou")


def dnesni_bez_jmena():
    """{(kniha, cetl): počet} dnešních řádků, u kterých jméno chybí."""
    pocty = collections.Counter()
    for soubor, sloupec in SOUBORY.items():
        for p in sorted((REPO / "knihy").glob(f"*/*/{soubor}")):
            kniha = f"{p.parent.parent.name}/{p.parent.name}"
            hodnoty = collections.Counter(r.get(sloupec) or "" for r in tsv.slovniky(p))
            pocty.update({(kniha, c): n for c, n in hodnoty.items() if bez_jmena(c)})
    return pocty


def vlastnici(radky, puvod, hledane):
    """Komu patří hledané dvojice: ({(kniha, cetl): {vlastník: řádků}}, {autor commitu: účet}).
    Vlastník je (účet, větev), u commitu mimo pull request (None, autor commitu). Řádek patří tomu, kdo ho přidal první;
    pozdější oprava jiných sloupců ani přesun do jiné složky knihy mu ho nebere."""
    sloupce = {"precteno.tsv": 7}
    prvni, patri, puvodni = set(), collections.defaultdict(collections.Counter), {}
    ucty = collections.defaultdict(collections.Counter)
    for commit, autor, kniha, soubor, r in radky:
        if soubor not in sloupce or SOUBORY[soubor] in r:
            if SOUBORY[soubor] not in r:
                continue
            sloupce[soubor] = r.index(SOUBORY[soubor])
            continue
        i = sloupce[soubor]
        if len(r) <= i:
            continue
        cetl, ucet = r[i], puvod.get(commit)
        if ucet:
            ucty[autor][ucet[0]] += 1
        if not bez_jmena(cetl):
            continue
        vlastnik = ucet or (None, autor)
        # Krátký zápis (jen jméno dítěte) může být stejný ve dvou knihách, celý ne.
        if soubor == "precteno.tsv" and len(r[4]) > 25:
            vlastnik = puvodni.setdefault((*r[:3], r[4], cetl), vlastnik)
        klic = (kniha, soubor, *r[:3], r[4][:60] if len(r) > 4 else "", cetl)
        if (kniha, cetl) in hledane and klic not in prvni:
            prvni.add(klic)
            patri[kniha, cetl][vlastnik] += 1
    return patri, {a: c.most_common(1)[0][0] for a, c in ucty.items()}


def autor_issue(repo, cislo):
    """Účet autora issue; prázdné, když ho GitHub neřekne."""
    r = subprocess.run(["gh", "api", f"repos/{repo}/issues/{cislo}", "--jq", ".user.login"], capture_output=True, text=True,
                       encoding="utf-8")
    return r.stdout.strip() if r.returncode == 0 else ""


def ucet_vlastnika(vlastnik, ucty, spravce, issue):
    """Účet, kterému řádky patří; prázdný u sběrné schránky a formuláře na webu, kudy posílají lidé bez účtu, None, když
    ho zjistit nejde."""
    ucet, vetev = vlastnik
    if ucet is None:
        return ucty.get(vetev)
    if vetev.startswith(SCHRANKA):
        return ""
    if ucet == spravce and (m := VETEV_ISSUE.fullmatch(vetev)):
        ucet = issue(m[1])
        return "" if ucet and ucet.endswith("[bot]") else ucet or None
    return ucet


def ctenar_uctu(ucet, vetev, uvedeni):
    """Čtenář zápisů bez jména: jméno, které účet v číselníku už má ({účet: {jméno: řádků}}), jinak skupina."""
    if not ucet and vetev.startswith(SCHRANKA):
        return MAPA
    return uvedeni[ucet].most_common(1)[0][0] if uvedeni.get(ucet) else NEUVEDENO


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--nanecisto", action="store_true", help="číselník nezapisovat, jen vypsat, co by přibylo")
    ap.add_argument("--repo", default="pe-pan/matriky-index")
    a = ap.parse_args()
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        sys.exit("ctenari.py potřebuje celou historii gitu (fetch-depth: 0)")
    dnes = dnesni_bez_jmena()
    stare = {(r["kniha"], r["cetl"]): r["ctenar"] for r in tsv.slovniky(CTENARI)} if CTENARI.exists() else {}
    puvod = puvod_commitu(git("log", "--topo-order", "--format=%H%x09%P%x09%s"))
    patri, ucty = vlastnici(pridane_radky(), puvod, dnes)
    spravce, issue_autori = a.repo.split("/")[0], {}

    def issue(cislo):
        if cislo not in issue_autori:
            issue_autori[cislo] = autor_issue(a.repo, cislo)
        return issue_autori[cislo]

    # Dvojici, kterou v jedné knize mají dva lidé, dostane ten s víc řádky.
    vlastnik = {k: v.most_common(1)[0][0] for k, v in patri.items()}
    uvedeni = collections.defaultdict(collections.Counter)
    for klic in stare.keys() & vlastnik.keys():
        if ucet := ucet_vlastnika(vlastnik[klic], ucty, spravce, issue):
            uvedeni[ucet][stare[klic]] += 1
    nove, nezname = {}, collections.Counter()
    for klic in vlastnik.keys() - stare.keys():
        ucet = ucet_vlastnika(vlastnik[klic], ucty, spravce, issue)
        if ucet is None:
            nezname[klic[0], vlastnik[klic][1]] += dnes[klic]
        elif ucet != spravce:
            nove[klic] = ctenar_uctu(ucet, vlastnik[klic][1], uvedeni)
    vysledek = {k: v for k, v in stare.items() if k in dnes} | nove
    if not a.nanecisto and vysledek != stare:
        with open(CTENARI, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t", lineterminator="\n")
            w.writerow(HLAVICKA)
            w.writerows((*k, v) for k, v in sorted(vysledek.items()))
    pocty = collections.Counter()
    for k, v in nove.items():
        pocty[v] += dnes[k]
    print(f"číselník čtenářů: přibylo {len(nove)} řádků ({sum(pocty.values())} zápisů a přepsaných řádků), "
          f"vyřazeno {len(stare.keys() - dnes.keys())}, celkem {len(vysledek)}")
    for jmeno, n in pocty.most_common():
        print(f"  {jmeno}: {n}")
    for (kniha, odkud), n in nezname.items():
        print(f"  čtenář se nezjistil: {kniha} ({odkud}), {n}")


if __name__ == "__main__":
    main()
