#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""odt_to_latex.py - convertitore generico da OpenDocument (.odt) a libro LaTeX.

Pipeline a tre stadi, senza stato nascosto fra gli stadi:

    ODT (archivio .odt o cartella gia' scompattata)
        -> stadio 1: parsing -> IR grezza (Blocco/Run, stili risolti)
        -> stadio 2: classificazione (tabella REGOLE) -> IR del libro (Nodo)
        -> stadio 3: rendering -> contenuto.tex + frontmateria.tex + immagini/

Il modulo non deduce mai la forma di un blocco dal nome di uno stile: la deduce
dal testo, dal livello di outline e dalle proprieta' *risolte* camminando la
catena parent-style-name. Le euristiche specifiche del libro vivono in un solo
posto, la sezione "REGOLE DI CLASSIFICAZIONE".

Uso:
    python odt_to_latex.py [<libro.odt>] --out <cartella> [--titolo T]
        [--sottotitolo S] [--autore A] [--formato libro|a4]
        [--stile classico|moderno] [--solo-template] [--dpi-immagini N] [--report]
"""

from __future__ import annotations

import argparse
import collections
import io
import json
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path

# ---------------------------------------------------------------- namespaces

NS = {
    'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0',
    'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0',
    'style': 'urn:oasis:names:tc:opendocument:xmlns:style:1.0',
    'fo': 'urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0',
    'draw': 'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0',
    'svg': 'urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0',
    'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
    'meta': 'urn:oasis:names:tc:opendocument:xmlns:meta:1.0',
    'dc': 'http://purl.org/dc/elements/1.1/',
    'xlink': 'http://www.w3.org/1999/xlink',
}


def qn(prefisso: str, nome: str) -> str:
    return '{%s}%s' % (NS[prefisso], nome)


def locale(tag: str) -> str:
    return tag.split('}')[-1]


# ------------------------------------------------------------------- errori


class ErroreConversione(Exception):
    """Errore di conversione: nome stabile, messaggio azionabile, niente corruzione silenziosa."""


class ErroreStile(ErroreConversione):
    """Uno stile o una sua proprieta' non e' risolvibile."""


class ErroreCarattere(ErroreConversione):
    """Un carattere non e' mappabile in LaTeX."""


class ErroreTabella(ErroreConversione):
    """Una tabella e' malformata o fuori dal vocabolario LaTeX."""


class ErroreModuloStile(ErroreConversione):
    """Il modulo latex_book_style non e' importabile."""


ERRORE_MODULO_STILE = (
    'modulo latex_book_style non importabile: %s\n'
    '  atteso: %s/latex_book_style.py con render_template(meta) -> str\n'
    '  senza di esso stile-libro.tex non viene scritto; contenuto.tex, frontmateria.tex, '
    'immagini/, metadata.json e il file principale vengono scritti comunque'
)


# ------------------------------------------------------------------ IR (spec)


@dataclass
class Run:
    """Una porzione di testo inline con formattazione uniforme."""

    testo: str
    grassetto: bool = False
    corsivo: bool = False
    sottolineato: bool = False
    maiuscoletto: bool = False
    apice: bool = False
    pedice: bool = False
    link: str | None = None


@dataclass
class Nodo:
    """Un blocco del libro; `tipo` discrimina."""

    tipo: str
    runs: list = field(default_factory=list)
    titolo: str = ""
    numero: int | None = None
    livello: int = 1
    voci: list = field(default_factory=list)
    righe: list = field(default_factory=list)
    intestazioni: int = 0
    colonne: int = 0
    file: str = ""
    didascalia: str = ""
    fonte: str = ""
    etichetta: str = ""
    # Le proprieta' di resa che il vocabolario di macro chiede ma che l'elenco
    # dei campi della spec non nomina: `figura` e' un float oppure un
    # \figurainline, il terzo argomento di \figura e' la larghezza, `elenco`
    # sceglie fra \begin{elenco} e \begin{elencoNumerato}, e per `guida` il
    # livello 1 significa "primo paragrafo di un capitolo" (quindi
    # \paragrafoCapolettera) mentre il livello 2 significa "dopo un titolo"
    # (quindi \paragrafoGuida).
    in_linea: bool = False
    larghezza_cm: float = 0.0
    ordinato: bool = False


# --------------------------------------------------- IR grezza (stadio 1)


@dataclass
class Immagine:
    href: str
    larghezza_cm: float


@dataclass
class Blocco:
    """Un blocco grezzo in ordine di documento, prima della classificazione."""

    tipo: str                       # p | h | elenco | tabella | cornice
    stile: str | None = None
    testo: str = ""
    runs: list = field(default_factory=list)
    props: dict = field(default_factory=dict)
    livello_outline: int | None = None
    immagini: list = field(default_factory=list)
    voci: list = field(default_factory=list)       # elenco: list[list[Blocco]]
    righe: list = field(default_factory=list)      # tabella: list[list[list[Run]]]
    intestazioni: int = 0
    colonne: int = 0
    ordinato: bool = False
    copertina: bool = False
    vuoto: bool = False
    didascalia: str = ""
    assorbito: bool = False


# -------------------------------------------------------- misure e costanti

CM_PER_INCH = 2.54
LARGHEZZA_TESTO_CM_PREDEFINITA = 17.0
# struttura attesa del libro di riferimento; se vuoto il report non giudica
ATTESI_LIBRO = {'capitolo': 49}

_UNITA_CM = {'cm': 1.0, 'mm': 0.1, 'in': CM_PER_INCH, 'pt': CM_PER_INCH / 72.0,
             'pc': CM_PER_INCH / 6.0, 'px': CM_PER_INCH / 96.0}
_RIC_MISURA = re.compile(r'^\s*([0-9]+(?:\.[0-9]+)?)\s*(cm|mm|in|pt|pc|px)?\s*$')


def misura_cm(valore: str | None, contesto: str) -> float:
    if valore is None:
        raise ErroreStile('misura assente per %s' % contesto)
    m = _RIC_MISURA.match(valore)
    if not m:
        raise ErroreStile('misura non interpretabile %r per %s' % (valore, contesto))
    return float(m.group(1)) * _UNITA_CM.get(m.group(2) or 'cm', 1.0)


def punti(valore: str | None, predefinito: float | None = None) -> float | None:
    if valore is None:
        return predefinito
    m = _RIC_MISURA.match(valore)
    if not m or (m.group(2) or 'pt') != 'pt':
        raise ErroreStile('font-size non interpretabile: %r' % valore)
    return float(m.group(1))


# ---------------------------------------------------- lettura della sorgente


class SorgenteODT:
    """Accesso in sola lettura ai membri di un ODT (cartella o archivio)."""

    def xml(self, nome: str) -> ET.Element:
        raise NotImplementedError

    def apri(self, percorso: str):
        raise NotImplementedError

    def esiste(self, percorso: str) -> bool:
        raise NotImplementedError


class SorgenteCartella(SorgenteODT):
    def __init__(self, cartella: Path):
        self.cartella = cartella

    def xml(self, nome: str) -> ET.Element:
        percorso = self.cartella / nome
        if not percorso.is_file():
            raise ErroreConversione('membro ODT mancante: %s' % percorso)
        try:
            return ET.parse(str(percorso)).getroot()
        except ET.ParseError as exc:
            raise ErroreConversione('XML non valido in %s: %s' % (percorso, exc))

    def apri(self, percorso: str):
        return open(self.cartella / percorso, 'rb')

    def esiste(self, percorso: str) -> bool:
        return (self.cartella / percorso).is_file()


class SorgenteArchivio(SorgenteODT):
    def __init__(self, percorso: Path):
        self.percorso = percorso
        self.zip = zipfile.ZipFile(percorso)

    def xml(self, nome: str) -> ET.Element:
        try:
            with self.zip.open(nome) as fh:
                return ET.fromstring(fh.read())
        except KeyError:
            raise ErroreConversione('membro ODT mancante: %s in %s' % (nome, self.percorso))
        except ET.ParseError as exc:
            raise ErroreConversione('XML non valido in %s: %s' % (nome, exc))

    def apri(self, percorso: str):
        return self.zip.open(percorso)

    def esiste(self, percorso: str) -> bool:
        return percorso in self.zip.namelist()


def apri_sorgente(percorso: Path) -> SorgenteODT:
    if percorso.is_dir():
        return SorgenteCartella(percorso)
    if not percorso.exists():
        raise ErroreConversione('sorgente non trovata: %s' % percorso)
    if not zipfile.is_zipfile(percorso):
        raise ErroreConversione("sorgente non e' un ODT valido: %s" % percorso)
    return SorgenteArchivio(percorso)


def larghezza_testo_cm(sorgente: SorgenteODT) -> tuple[float, str]:
    """Larghezza della colonna di testo dichiarata dal layout di pagina dell'ODT."""
    try:
        radice = sorgente.xml('styles.xml')
    except ErroreConversione:
        return LARGHEZZA_TESTO_CM_PREDEFINITA, 'predefinita'
    for layout in radice.iter(qn('style', 'page-layout')):
        props = layout.find(qn('style', 'page-layout-properties'))
        if props is None:
            continue
        larghezza = props.get(qn('fo', 'page-width'))
        margini = (props.get(qn('fo', 'margin-left')), props.get(qn('fo', 'margin-right')))
        if not larghezza or not all(margini):
            continue
        contesto = 'layout di pagina %r' % (layout.get(qn('style', 'name')) or '?')
        totale = misura_cm(larghezza, contesto)
        for margine in margini:
            totale -= misura_cm(margine, contesto)
        if totale > 1.0:
            return totale, layout.get(qn('style', 'name')) or '?'
    return LARGHEZZA_TESTO_CM_PREDEFINITA, 'predefinita'


def statistiche_documento(sorgente: SorgenteODT) -> dict:
    """Contatori dichiarati dall'ODT stesso in meta.xml (tabella/immagini/pagine/parole)."""
    try:
        radice = sorgente.xml('meta.xml')
    except ErroreConversione:
        return {}
    fuori: dict[str, int] = {}
    for statistiche in radice.iter(qn('meta', 'document-statistic')):
        for chiave, valore in statistiche.attrib.items():
            nome = locale(chiave)
            if nome.endswith('-count'):
                fuori[nome[:-6]] = int(valore)
    for tag in ('date',):
        trovato = radice.find('.//' + qn('dc', tag))
        if trovato is not None and trovato.text:
            fuori['data'] = trovato.text
    return fuori


# ---------------------------------------------------- risoluzione degli stili


class Stili:
    """Risolve le proprieta' di paragrafo e di carattere camminando parent-style-name.

    Nessuna proprieta' viene dedotta dal nome di uno stile: solo dalla catena dei
    genitori, a partire dallo stile predefinito della famiglia.
    """

    def __init__(self, sorgente: SorgenteODT):
        self.paragrafi: dict[str, dict] = {}
        self.caratteri: dict[str, dict] = {}
        self.grafici: dict[str, dict] = {}
        self.predefinito: dict[str, dict] = {}
        for nodo in (sorgente.xml('styles.xml'), sorgente.xml('content.xml')):
            self._assorbi(nodo)

    def _assorbi(self, radice: ET.Element) -> None:
        for st in radice.iter(qn('style', 'style')):
            famiglia = st.get(qn('style', 'family'))
            nome = st.get(qn('style', 'name'))
            if not nome:
                continue
            props: dict = {}
            for figlio in st:
                if locale(figlio.tag) in ('text-properties', 'paragraph-properties',
                                          'graphic-properties'):
                    for chiave, valore in figlio.attrib.items():
                        props[locale(chiave)] = valore
                elif locale(figlio.tag) == 'parent-style-name':
                    props['__genitore'] = figlio.get(qn('style', 'name'))
            if st.get(qn('style', 'parent-style-name')):
                props['__genitore'] = st.get(qn('style', 'parent-style-name'))
            if famiglia == 'paragraph':
                self.paragrafi[nome] = props
            elif famiglia == 'text':
                self.caratteri[nome] = props
            elif famiglia == 'graphic':
                self.grafici[nome] = props
        for st in radice.iter(qn('style', 'default-style')):
            famiglia = st.get(qn('style', 'family'))
            if not famiglia:
                continue
            base = self.predefinito.setdefault(famiglia, {})
            for figlio in st:
                if locale(figlio.tag) in ('text-properties', 'paragraph-properties',
                                          'graphic-properties'):
                    for chiave, valore in figlio.attrib.items():
                        base[locale(chiave)] = valore

    def _risolvi(self, nome: str | None, tabella: dict, famiglia: str) -> dict:
        base = dict(self.predefinito.get(famiglia, {}))
        if not nome:
            return base
        catena: list[str] = []
        visto: set[str] = set()
        corrente: str | None = nome
        while corrente:
            if corrente in visto:
                raise ErroreStile('catena di stili ciclica su %r' % nome)
            visto.add(corrente)
            if corrente not in tabella:
                if not catena:
                    raise ErroreStile(
                        'stile %s non risolvibile: %r assente da styles.xml e dagli '
                        'stili automatici di content.xml' % (famiglia, corrente))
                break
            catena.append(corrente)
            corrente = tabella[corrente].get('__genitore')
        for anello in reversed(catena):
            base.update({k: v for k, v in tabella[anello].items() if k != '__genitore'})
        return base

    def paragrafo(self, nome: str | None) -> dict:
        return self._risolvi(nome, self.paragrafi, 'paragraph')

    def carattere(self, nome: str | None) -> dict:
        return self._risolvi(nome, self.caratteri, 'text')

    def grafico(self, nome: str | None) -> dict:
        return self._risolvi(nome, self.grafici, 'graphic')


# proprieta' risolte -> campi del Run
def _grassetto(props: dict) -> bool:
    peso = props.get('font-weight')
    if peso is None:
        return False
    if peso == 'bold':
        return True
    try:
        return float(peso) >= 600
    except ValueError:
        return False


def _corsivo(props: dict) -> bool:
    return props.get('font-style') in ('italic', 'oblique')


def _sottolineato(props: dict) -> bool:
    return (props.get('text-underline-style') or 'none') != 'none'


def _maiuscoletto(props: dict) -> bool:
    return props.get('font-variant') == 'small-caps'


def _posizione(props: dict) -> tuple[bool, bool]:
    pos = (props.get('text-position') or '').split()
    if not pos:
        return False, False
    return pos[0] == 'super', pos[0] == 'sub'


def run_da(props: dict, testo: str, link: str | None) -> Run:
    apice, pedice = _posizione(props)
    return Run(testo=testo, grassetto=_grassetto(props), corsivo=_corsivo(props),
               sottolineato=_sottolineato(props), maiuscoletto=_maiuscoletto(props),
               apice=apice, pedice=pedice, link=link)


# ------------------------------------------------------------ stadio 1: parse


class LettoreODT:
    """Trasforma content.xml in una lista piatta di Blocco, in ordine di documento."""

    def __init__(self, sorgente: SorgenteODT, stili: Stili):
        self.sorgente = sorgente
        self.stili = stili
        self.avvisi: list[str] = []
        radice = sorgente.xml('content.xml')
        corpo = radice.find(qn('office', 'body') + '/' + qn('office', 'text'))
        if corpo is None:
            raise ErroreConversione('content.xml senza office:body/office:text')
        self.corpo = corpo
        self.stili_elenco = self._stili_elenco(radice)
        self.elenchi_ereditati = 0

    @staticmethod
    def _stili_elenco(radice: ET.Element) -> dict[str, bool]:
        """nome dello stile di elenco -> True se numerato al primo livello."""
        fuori: dict[str, bool] = {}
        for lista in radice.iter(qn('text', 'list-style')):
            nome = lista.get(qn('style', 'name'))
            if not nome:
                continue
            primo = None
            for livello in lista:
                if not locale(livello.tag).startswith('list-level-style'):
                    continue
                if primo is None or livello.get(qn('text', 'level')) == '1':
                    primo = livello
            if primo is not None:
                fuori[nome] = locale(primo.tag) == 'list-level-style-number'
        return fuori

    def leggi(self) -> list[Blocco]:
        blocchi: list[Blocco] = []
        for elemento in self.corpo:
            nome = locale(elemento.tag)
            if nome in ('p', 'h'):
                blocchi.append(self._paragrafo(elemento, nome))
            elif nome == 'list':
                blocco = self._elenco(elemento)
                if blocco is not None:
                    blocchi.append(blocco)
            elif nome == 'table':
                blocchi.append(self._tabella(elemento))
            elif nome == 'frame':
                immagini = self._immagini_di(elemento)
                blocchi.append(Blocco(tipo='cornice', immagini=immagini, vuoto=not immagini))
            elif nome == 'section':
                blocchi.extend(self._sezione(elemento))
            # sequence-decls, soft-page-break, forme vuote: ignorati
        return blocchi

    def _sezione(self, elemento: ET.Element) -> list[Blocco]:
        fuori: list[Blocco] = []
        for figlio in elemento:
            nome = locale(figlio.tag)
            if nome in ('p', 'h'):
                fuori.append(self._paragrafo(figlio, nome))
            elif nome == 'list':
                blocco = self._elenco(figlio)
                if blocco is not None:
                    fuori.append(blocco)
            elif nome == 'table':
                fuori.append(self._tabella(figlio))
        return fuori

    # ---- paragrafi e titoli

    def _paragrafo(self, elemento: ET.Element, tag: str) -> Blocco:
        stile = elemento.get(qn('text', 'style-name'))
        props = self.stili.paragrafo(stile)
        runs: list[Run] = []
        immagini: list[Immagine] = []
        self._inline(elemento, props, None, runs, immagini)
        copertina = any(c.find(qn('draw', 'text-box')) is not None
                        for c in elemento.iter(qn('draw', 'frame')))
        livello = elemento.get(qn('text', 'outline-level')) or props.get('outline-level')
        testo = ''.join(r.testo for r in runs)
        blocco = Blocco(
            tipo=tag, stile=stile, testo=testo, runs=runs, props=props,
            livello_outline=int(livello) if livello else None,
            immagini=immagini, copertina=copertina)
        blocco.vuoto = not testo.strip() and not immagini and not copertina
        return blocco

    def _inline(self, elemento: ET.Element, props: dict, link: str | None,
                runs: list[Run], immagini: list[Immagine]) -> None:
        if elemento.text:
            runs.append(run_da(props, elemento.text, link))
        for figlio in elemento:
            nome = locale(figlio.tag)
            if nome == 'span':
                nuove = dict(props)
                nuove.update(self.stili.carattere(figlio.get(qn('text', 'style-name'))))
                self._inline(figlio, nuove, link, runs, immagini)
            elif nome == 'a':
                self._inline(figlio, props, figlio.get(qn('xlink', 'href')), runs, immagini)
            elif nome == 's':
                runs.append(run_da(props, ' ' * int(figlio.get(qn('text', 'c')) or 1), link))
            elif nome in ('tab', 'line-break'):
                runs.append(run_da(props, ' ', link))
            elif nome == 'soft-page-break':
                pass
            elif nome == 'frame':
                immagini.extend(self._immagini_di(figlio))
            elif nome == 'image':
                pass
            elif nome == 'note':
                corpo = figlio.find(qn('text', 'note-body'))
                if corpo is not None:
                    self._inline(corpo, props, link, runs, immagini)
                    self.avvisi.append("nota a pie' di pagina appiattita nel testo")
            else:
                self._inline(figlio, props, link, runs, immagini)
            if figlio.tail:
                runs.append(run_da(props, figlio.tail, link))

    # ---- immagini

    def _immagini_di(self, cornice: ET.Element) -> list[Immagine]:
        fuori: list[Immagine] = []
        for immagine in cornice.iter(qn('draw', 'image')):
            href = immagine.get(qn('xlink', 'href')) or ''
            larghezza = immagine.get(qn('svg', 'width')) or cornice.get(qn('svg', 'width'))
            contesto = 'draw:frame %r' % (cornice.get(qn('draw', 'name')) or '?')
            if larghezza is None:
                larghezza = self.stili.grafico(cornice.get(qn('draw', 'style-name'))).get('width')
                if larghezza is None:
                    self.avvisi.append('larghezza non dichiarata per %s: uso %s cm'
                                       % (contesto, LARGHEZZA_TESTO_CM_PREDEFINITA))
                    larghezza = '%scm' % LARGHEZZA_TESTO_CM_PREDEFINITA
            fuori.append(Immagine(href=href, larghezza_cm=misura_cm(larghezza, contesto)))
        return fuori

    # ---- elenchi

    def _elenco(self, elemento: ET.Element, ereditato: bool | None = None) -> Blocco | None:
        items = [f for f in elemento if locale(f.tag) == 'list-item']
        if not items:
            return Blocco(tipo='elenco', vuoto=True)
        stile = elemento.get(qn('text', 'style-name'))
        if stile is None:
            ordinato = bool(ereditato)
            self.elenchi_ereditati += 1
        else:
            ordinato = bool(self.stili_elenco.get(stile, False))
            if stile not in self.stili_elenco:
                self.avvisi.append('stile di elenco dichiarato ma non trovato: %r' % stile)
        blocco = Blocco(tipo='elenco', stile=stile, ordinato=ordinato)
        for item in items:
            voce: list[Blocco] = []
            for figlio in item:
                nome = locale(figlio.tag)
                if nome in ('p', 'h'):
                    voce.append(self._paragrafo(figlio, nome))
                elif nome == 'list':
                    annidato = self._elenco(figlio, ordinato)
                    if annidato is not None:
                        voce.append(annidato)
            blocco.voci.append(voce)
        blocco.vuoto = not blocco.voci
        return blocco

    # ---- tabelle

    def _tabella(self, elemento: ET.Element) -> Blocco:
        nome = elemento.get(qn('table', 'name')) or '?'
        righe: list[list[list[Run]]] = []
        intestazioni = 0
        for contenitore in elemento:
            tipo = locale(contenitore.tag)
            if tipo == 'table-header-rows':
                for riga in self._righe(contenitore, nome):
                    righe.append(riga)
                    intestazioni += 1
            elif tipo == 'table-rows':
                righe.extend(self._righe(contenitore, nome))
            elif tipo == 'table-row':
                righe.append(self._riga(contenitore, nome))
            elif tipo == 'table-column':
                pass
            elif tipo in ('soft-page-break', 'sequence-decls'):
                pass
            else:
                raise ErroreTabella('tabella %r: elemento %r non gestito'
                                    % (nome, locale(contenitore.tag)))
        if not righe:
            raise ErroreTabella('tabella %r senza righe' % nome)
        colonne = max(len(r) for r in righe)
        if colonne == 0:
            raise ErroreTabella('tabella %r senza celle' % nome)
        return Blocco(tipo='tabella', righe=righe, intestazioni=intestazioni, colonne=colonne)

    def _righe(self, contenitore: ET.Element, nome: str) -> list[list[list[Run]]]:
        return [self._riga(r, nome) for r in contenitore if locale(r.tag) == 'table-row']

    def _riga(self, riga: ET.Element, nome: str) -> list[list[Run]]:
        if riga.get(qn('table', 'visibility')) == 'collapse':
            return []
        celle: list[list[Run]] = []
        for cella in riga:
            tipo = locale(cella.tag)
            if tipo == 'covered-table-cell':
                celle.append([])
                continue
            if tipo != 'table-cell':
                continue
            runs: list[Run] = []
            for paragrafo in cella.iter():
                if locale(paragrafo.tag) not in ('p', 'h'):
                    continue
                if runs:
                    runs.append(Run(testo=' '))
                self._inline(paragrafo, self.stili.paragrafo(
                    paragrafo.get(qn('text', 'style-name'))), None, runs, [])
            for _ in range(int(cella.get(qn('table', 'number-columns-repeated')) or 1)):
                celle.append(list(runs))
            campate = int(cella.get(qn('table', 'number-columns-spanned')) or 1)
            for _ in range(campate - 1):
                celle.append([])
            if campate > 1:
                self.avvisi.append(
                    "tabella %r: cella su %d colonne resa come cella piu' celle vuote "
                    '(il vocabolario LaTeX non prevede il multicolonna)' % (nome, campate))
            if cella.get(qn('table', 'number-rows-spanned')):
                self.avvisi.append("tabella %r: cella su piu' righe resa come cella singola" % nome)
        return celle


# ==========================================================================
# REGOLE DI CLASSIFICAZIONE
# --------------------------------------------------------------------------
# Tutte le euristiche specifiche del libro vivono qui, in una tabella ordinata:
# in ordine di documento vince la prima regola la cui `prova` e' vera.
# ==========================================================================

RIC_CAPITOLO = re.compile(r'^Capitolo\s+(\d+)\s*\.?$')
RIC_VOCE_INDICE = re.compile(r'^Capitolo\s+\d+\s*[\u2014\u2013-]')
RIC_TITOLO_INDICE = re.compile(r'^(indice|sommario|indice generale)$', re.IGNORECASE)
RIC_AFORISMA = re.compile(
    r'^(?P<fonte>[^\u201c\u201d"\u00ab\u00bb]{2,60}?)\s*[\u201c"\u00ab](?P<testo>.+)$')
RIC_FONTE_INLINE = re.compile(
    r'[\u00bb\u201d]\s*\.?\s*(?P<fonte>[A-Z\u00c0-\u00dd][\w\u2019\'\.\-]*'
    r'(?:\s+[A-Z\u00c0-\u00dd][\w\u2019\'\.\-]*){0,3})\s*$')
RIC_NOME = re.compile(
    r"^[A-Z\u00c0-\u00dd][\w\u2019'\.\-]*"
    r"(?:\s+(?:di|de|da|van|von|del|della|dei|degli)?\s*[A-Z\u00c0-\u00dd][\w\u2019'\.\-]*){0,2}$")
RIC_SEPARATORE = re.compile(r'^(?:[\*\u2022\u00b7\u25cf\u25aa]\s*){3,}$|^[\*\-\u2013\u2014_]{3,}$')
RIC_VIRGOLETTA = re.compile(r'[\u00ab\u201c]')
RIC_SPAZI = re.compile(r'[ \t\u00a0]+')

ETICHETTE_RIQUADRO = (
    'Sintesi per il lettore',
    'Il principio cardine',
    'La riflessione finale',
    'Il paradosso della cura',
)

LIVELLI_SEZIONE = {1: 1, 2: 1, 3: 2, 4: 3}


@dataclass
class Contesto:
    """Stato del cursore di classificazione, condiviso dalle regole."""

    blocchi: list
    stili: Stili
    i: int = 0
    salta: int | None = None
    capitoli_visti: int = 0
    ultimo_titolo: str = ""
    ultimo_strutturale: str = ""
    stat: collections.Counter = field(default_factory=collections.Counter)
    scartati: collections.Counter = field(default_factory=collections.Counter)
    avvisi: list = field(default_factory=list)
    classificati: int = 0
    consumati: int = 0

    def __post_init__(self) -> None:
        self.intervallo_aforismi = _intervallo_aforismi(self.blocchi)

    def indice_successivo(self, passi: int = 4) -> int | None:
        """Primo blocco non vuoto dopo il cursore, entro `passi` blocchi."""
        for j in range(self.i + 1, min(len(self.blocchi), self.i + 1 + passi)):
            b = self.blocchi[j]
            if b.testo.strip() or b.immagini or b.tipo in ('tabella', 'elenco', 'cornice'):
                return j
        return None

    def consuma(self, fino: int) -> None:
        """Assorbe i blocchi da i+1 a `fino` compreso: i vuoti si scartano, gli altri si contano."""
        for k in range(self.i + 1, min(fino + 1, len(self.blocchi))):
            b = self.blocchi[k]
            if b.vuoto:
                self.scartati['paragrafo vuoto'] += 1
            else:
                self.consumati += 1
                self.avvisi.append('blocco assorbito da un altro nodo: %r' % b.testo[:50])
        self.salta = fino + 1


def _titolo_di(blocco: Blocco | None) -> str:
    return RIC_SPAZI.sub(' ', blocco.testo).strip() if blocco else ''


def _intervallo_aforismi(blocchi: list[Blocco]) -> range:
    """Blocchi che seguono un titolo 'Aforismi ...' fino al titolo o capitolo successivo.

    Fuori da quell'intervallo la forma `Nome "citazione"` e' prosa con una parola
    fra virgolette, non un aforisma.
    """
    inizio = next((i + 1 for i, b in enumerate(blocchi)
                   if b.tipo in ('p', 'h') and RIC_TITOLO_AFORISMI.match(b.testo)), None)
    if inizio is None:
        return range(0)
    for j in range(inizio, len(blocchi)):
        b = blocchi[j]
        if b.tipo == 'h' or (b.tipo in ('p', 'h') and RIC_CAPITOLO.match(b.testo.strip())):
            return range(inizio, j)
    return range(inizio, len(blocchi))


DIDASCALIA_CARATTERI_MINIMI = 25
DIDASCALIA_DISTANZA_MASSIMA = 4


def _e_didascalia(b: Blocco) -> bool:
    testo = b.testo.strip()
    return (b.tipo == 'p' and not b.immagini
            and len(testo) > DIDASCALIA_CARATTERI_MINIMI and testo.upper() == testo)


def accoppia_didascalie(blocchi: list[Blocco]) -> collections.Counter:
    """Unisce a ogni immagine la didascalia maiuscola piu' vicina, prima o dopo.

    Una maiuscola senza immagine entro `DIDASCALIA_DISTANZA_MASSIMA` blocchi non e'
    una didascalia e resta un paragrafo normale.
    """
    stat: collections.Counter = collections.Counter()
    candidate = {i for i, b in enumerate(blocchi) if _e_didascalia(b)}
    stat['maiuscole esaminate'] = len(candidate)
    usati: set[int] = set()
    for i, b in enumerate(blocchi):
        if not (b.tipo in ('p', 'h') and b.immagini):
            continue
        stat['figure'] += 1
        testo = b.testo.strip()
        if len(testo) > DIDASCALIA_CARATTERI_MINIMI and testo.upper() == testo:
            b.didascalia = RIC_SPAZI.sub(' ', testo).strip()
            stat["didascalie scritte nell'immagine"] += 1
            continue
        scelto = None
        for distanza in range(1, DIDASCALIA_DISTANZA_MASSIMA + 1):
            for j in (i + distanza, i - distanza):
                if j in candidate and j not in usati:
                    scelto = j
                    break
            if scelto is not None:
                break
        if scelto is None:
            stat['figure senza didascalia'] += 1
            continue
        usati.add(scelto)
        blocchi[scelto].assorbito = True
        b.didascalia = RIC_SPAZI.sub(' ', blocchi[scelto].testo).strip()
        stat['didascalie accoppiate'] += 1
    stat['maiuscole rimaste come testo'] = len(candidate - usati)
    return stat


def _bold_grandi(props: dict) -> bool:
    return _grassetto(props) and (punti(props.get('font-size'), 12.0) or 12.0) >= 13.0


def _bold_medi(props: dict) -> bool:
    return _grassetto(props) and (punti(props.get('font-size'), 12.0) or 12.0) < 13.0


CONNETTORI_NOME = {'di', 'de', 'da', 'van', 'von', 'del', 'della', 'dello', 'dei', 'degli'}
# parole che da sole non sono mai un nome: intercettano "Per", "Come", "Senza", ...
STOPWORD_NOME = {'per', 'con', 'tra', 'fra', 'nel', 'nella', 'sul', 'sulla', 'dal', 'dalla',
                 'il', 'lo', 'la', 'le', 'i', 'gli', 'un', 'uno', 'una', 'e', 'o', 'ma',
                 'se', 'che', 'non', 'piu', 'come', 'dove', 'quando', 'anche', 'senza',
                 'dopo', 'prima', 'ogni', 'tutto', 'tutta', 'questo', 'questa', 'esso',
                 'essa', 'cio', 'gia', 'qui', 'qua', 'solo', 'anche', 'molto', 'poco'}
RIC_TITOLO_AFORISMI = re.compile(r'^\s*aforismi\b', re.IGNORECASE)


def nome_plausibile(fonte: str) -> bool:
    """`Ippocrate`, `L'Autore`, `Leonardo da Vinci`: mai un frammento di frase."""
    fonte = fonte.strip()
    if not fonte or len(fonte) > 60:
        return False
    if any(c in fonte for c in ',.;:!?"\u00ab\u00bb\u201c\u201d'):
        return False
    parole = fonte.split()
    if not 1 <= len(parole) <= 5:
        return False
    if len(parole) == 1 and parole[0].lower() in STOPWORD_NOME:
        return False
    if not (parole[0][:1].isupper() and parole[-1][:1].isupper()):
        return False
    return all(p[:1].isupper() or p.lower() in CONNETTORI_NOME for p in parole)


def _taglia(runs: list[Run], da: int, a: int | None = None) -> list[Run]:
    """Sottostringa dei run fra le posizioni `da` e `a` del testo concatenato."""
    fuori: list[Run] = []
    posizione = 0
    for run in runs:
        inizio_run = posizione
        posizione += len(run.testo)
        if posizione <= da or (a is not None and inizio_run >= a):
            continue
        primo = max(0, da - inizio_run)
        ultimo = len(run.testo) if a is None else min(len(run.testo), a - inizio_run)
        pezzo = run.testo[primo:ultimo]
        if pezzo:
            fuori.append(replace(run, testo=pezzo))
    while fuori and not fuori[0].testo.strip():
        fuori.pop(0)
    if fuori:
        fuori[0] = replace(fuori[0], testo=fuori[0].testo.lstrip(' '))
    return fuori


def _senza_prefisso(runs: list[Run], quanti: int) -> list[Run]:
    """Toglie i primi `quanti` caratteri: l'etichetta o la fonte non si ripetono nel corpo."""
    return _taglia(runs, quanti)


# ---- regole ---------------------------------------------------------------


def _p_scarta_vuoto(cx: Contesto, b: Blocco) -> bool:
    return b.vuoto


def _r_scarta_vuoto(cx: Contesto, b: Blocco) -> list[Nodo]:
    if b.tipo == 'elenco':
        cx.scartati['elenco vuoto'] += 1
    elif b.tipo == 'cornice':
        cx.scartati['cornice vuota'] += 1
    else:
        cx.scartati['paragrafo vuoto'] += 1
    return []


def _p_indice(cx: Contesto, b: Blocco) -> bool:
    if b.tipo == 'elenco' and len(b.voci) >= 5:
        prima = b.voci[0]
        return bool(prima) and bool(RIC_VOCE_INDICE.match(_titolo_di(prima[0])))
    if b.tipo in ('p', 'h') and RIC_TITOLO_INDICE.match(b.testo.strip()):
        j = cx.indice_successivo(passi=40)
        return (j is not None and cx.blocchi[j].tipo == 'elenco' and len(cx.blocchi[j].voci) >= 5)
    return False


def _r_indice(cx: Contesto, b: Blocco) -> list[Nodo]:
    if b.tipo == 'elenco':
        cx.scartati['voci indice'] += len(b.voci)
        return []
    cx.scartati['titolo indice'] += 1
    j = cx.indice_successivo(passi=40)
    if j is not None:
        cx.consuma(j)
    return []


def _p_copertina(cx: Contesto, b: Blocco) -> bool:
    return b.copertina


def _r_copertina(cx: Contesto, b: Blocco) -> list[Nodo]:
    cx.scartati['sovrapposizione di copertina'] += 1
    cx.avvisi.append('sovrapposizione di copertina scartata: il frontespizio lo genera il template')
    return []


def _p_capitolo(cx: Contesto, b: Blocco) -> bool:
    return b.tipo in ('p', 'h') and bool(RIC_CAPITOLO.match(b.testo.strip()))


def _r_capitolo(cx: Contesto, b: Blocco) -> list[Nodo]:
    numero = int(RIC_CAPITOLO.match(b.testo.strip()).group(1))
    j = cx.indice_successivo()
    titolo = ''
    if (j is not None and cx.blocchi[j].tipo in ('p', 'h')
            and not RIC_CAPITOLO.match(cx.blocchi[j].testo.strip())):
        titolo = _titolo_di(cx.blocchi[j])
        cx.consuma(j)
    else:
        cx.avvisi.append('capitolo %d senza paragrafo di titolo' % numero)
    cx.capitoli_visti += 1
    cx.ultimo_titolo = titolo
    return [Nodo(tipo='capitolo', numero=numero, titolo=titolo)]


def _p_front_titolo(cx: Contesto, b: Blocco) -> bool:
    if cx.capitoli_visti:
        return False
    return b.tipo == 'h' or (b.tipo == 'p' and _bold_grandi(b.props))


def _r_front_titolo(cx: Contesto, b: Blocco) -> list[Nodo]:
    titolo = _titolo_di(b)
    livello_outline = b.livello_outline or 1
    cx.ultimo_titolo = titolo
    if b.tipo == 'h' and livello_outline >= 3:
        return [Nodo(tipo='sezione', titolo=titolo,
                     livello=LIVELLI_SEZIONE.get(livello_outline, 3))]
    return [Nodo(tipo='capitoloNN', titolo=titolo)]


def _fonte_aforisma(testo: str) -> tuple[str, int, int] | None:
    """(fonte, inizio del citato, fine del citato) in coordinate di `testo`.

    L'apice che apre e quello che chiude il citato vengono consumati insieme, cosi'
    il corpo dell'aforisma non porta segni di citazione spaiati.
    """
    intero = testo
    scorcio = intero.strip()
    m = RIC_AFORISMA.match(scorcio)
    if not m or not nome_plausibile(m.group('fonte')):
        return None
    scarto = len(intero) - len(scorcio)
    inizio = scarto + m.start('testo')
    fine = scarto + len(scorcio)
    if scorcio[-1:] in ('"', '\u201d', '\u00bb'):
        fine -= 1
    if fine <= inizio:
        return None
    return m.group('fonte').strip(), inizio, fine


def _p_aforisma(cx: Contesto, b: Blocco) -> bool:
    return (b.tipo == 'p' and cx.i in cx.intervallo_aforismi
            and _fonte_aforisma(b.testo) is not None)


def _r_aforisma(cx: Contesto, b: Blocco) -> list[Nodo]:
    fonte, inizio, fine = _fonte_aforisma(b.testo)
    return [Nodo(tipo='aforisma', fonte=fonte, runs=_taglia(b.runs, inizio, fine))]


def _p_avviso(cx: Contesto, b: Blocco) -> bool:
    if cx.capitoli_visti or b.tipo not in ('p', 'h') or not b.testo.strip():
        return False
    return ((punti(b.props.get('font-size'), 12.0) or 12.0) <= 9.0
            and b.props.get('text-align') == 'center')


def _r_avviso(cx: Contesto, b: Blocco) -> list[Nodo]:
    return [Nodo(tipo='avviso', runs=b.runs)]


def _p_cornice(cx: Contesto, b: Blocco) -> bool:
    return b.tipo == 'cornice' and bool(b.immagini)


def _r_cornice(cx: Contesto, b: Blocco) -> list[Nodo]:
    img = b.immagini[0]
    return [Nodo(tipo='figura', file=img.href, larghezza_cm=img.larghezza_cm)]

def _p_sezione_h(cx: Contesto, b: Blocco) -> bool:
    return b.tipo == 'h'


def _r_sezione_h(cx: Contesto, b: Blocco) -> list[Nodo]:
    livello_outline = b.livello_outline or 1
    if livello_outline not in LIVELLI_SEZIONE:
        cx.avvisi.append('outline-level %s fuori dalla mappa: reso come subsubsection'
                         % livello_outline)
    titolo = _titolo_di(b)
    cx.ultimo_titolo = titolo
    return [Nodo(tipo='sezione', titolo=titolo,
                 livello=LIVELLI_SEZIONE.get(livello_outline, 3))]


def _p_sezione_bold(cx: Contesto, b: Blocco) -> bool:
    if b.tipo != 'p' or not b.testo.strip():
        return False
    if _bold_grandi(b.props):
        return True
    testo = b.testo.strip()
    return _bold_medi(b.props) and len(testo) <= 90 and not testo.endswith(':')


def _r_sezione_bold(cx: Contesto, b: Blocco) -> list[Nodo]:
    titolo = _titolo_di(b)
    cx.ultimo_titolo = titolo
    return [Nodo(tipo='sezione', titolo=titolo, livello=1 if _bold_grandi(b.props) else 2)]


def _etichetta_riquadro(testo: str) -> tuple[str, int] | None:
    testo = testo.strip()
    basso = testo.lower()
    for etichetta in ETICHETTE_RIQUADRO:
        if not basso.startswith(etichetta.lower()) or len(testo) <= len(etichetta):
            continue
        coda = testo[len(etichetta):]
        if coda[:1] not in (':', '.'):
            continue
        taglio = len(etichetta) + len(coda) - len(coda.lstrip(': .'))
        return etichetta, taglio
    return None


def _p_riquadro(cx: Contesto, b: Blocco) -> bool:
    return b.tipo in ('p', 'h') and _etichetta_riquadro(b.testo) is not None


def _r_riquadro(cx: Contesto, b: Blocco) -> list[Nodo]:
    etichetta, taglio = _etichetta_riquadro(b.testo)
    return [Nodo(tipo='riquadro', etichetta=etichetta, runs=_senza_prefisso(b.runs, taglio))]


def _p_citazione(cx: Contesto, b: Blocco) -> bool:
    return b.tipo in ('p', 'h') and bool(RIC_VIRGOLETTA.match(b.testo.strip()[:1]))


def _r_citazione(cx: Contesto, b: Blocco) -> list[Nodo]:
    fonte = ''
    m = RIC_FONTE_INLINE.search(b.testo.strip())
    if m:
        fonte = m.group('fonte')
    else:
        j = cx.indice_successivo()
        if j is not None and _nome_persona(cx.blocchi[j]):
            fonte = _titolo_di(cx.blocchi[j])
            cx.consuma(j)
    return [Nodo(tipo='citazione', runs=b.runs, fonte=fonte)]


def _nome_persona(b: Blocco) -> bool:
    testo = b.testo.strip()
    return (b.tipo == 'p' and bool(testo) and len(testo) <= 40 and ',' not in testo
            and bool(RIC_NOME.match(testo)))


def _p_assorbito(cx: Contesto, b: Blocco) -> bool:
    """Blocco gia' usato come didascalia di una figura: non si rende due volte."""
    return b.assorbito


def _r_assorbito(cx: Contesto, b: Blocco) -> list[Nodo]:
    cx.scartati['didascalia assorbita da una figura'] += 1
    return []


def _p_figura_senza_testo(cx: Contesto, b: Blocco) -> bool:
    """Un'immagine dentro un paragrafo o un titolo non e' un titolo: e' una figura."""
    return b.tipo in ('p', 'h') and bool(b.immagini) and not b.testo.strip()


def _p_figura_con_testo(cx: Contesto, b: Blocco) -> bool:
    return b.tipo in ('p', 'h') and bool(b.immagini) and bool(b.testo.strip())


def _r_figura(cx: Contesto, b: Blocco) -> list[Nodo]:
    img = b.immagini[0]
    base = dict(file=img.href, larghezza_cm=img.larghezza_cm)
    if b.didascalia:
        return [Nodo(tipo='figura', didascalia=b.didascalia, **base)]
    testo = RIC_SPAZI.sub(' ', b.testo).strip()
    if testo:
        return [Nodo(tipo='figura', in_linea=True, runs=b.runs, **base)]
    return [Nodo(tipo='figura', **base)]


def _p_elenco(cx: Contesto, b: Blocco) -> bool:
    return b.tipo == 'elenco'


def _r_elenco(cx: Contesto, b: Blocco) -> list[Nodo]:
    return [_elenco_a_nodo(b, 1)]


def _elenco_a_nodo(b: Blocco, livello: int) -> Nodo:
    nodo = Nodo(tipo='elenco', ordinato=b.ordinato, livello=livello)
    for voce in b.voci:
        figli: list[Nodo] = []
        for blocco in voce:
            if blocco.tipo == 'elenco':
                figli.append(_elenco_a_nodo(blocco, livello + 1))
            elif blocco.tipo in ('p', 'h') and (blocco.testo.strip() or blocco.immagini):
                figli.append(Nodo(tipo='paragrafo', runs=blocco.runs))
        nodo.voci.append(figli)
    return nodo


def _p_tabella(cx: Contesto, b: Blocco) -> bool:
    return b.tipo == 'tabella'


def _r_tabella(cx: Contesto, b: Blocco) -> list[Nodo]:
    return [Nodo(tipo='tabella', righe=b.righe, intestazioni=b.intestazioni,
                 colonne=b.colonne, titolo=cx.ultimo_titolo)]


def _p_separatore(cx: Contesto, b: Blocco) -> bool:
    return b.tipo in ('p', 'h') and bool(RIC_SEPARATORE.match(b.testo.strip()))


def _r_separatore(cx: Contesto, b: Blocco) -> list[Nodo]:
    return [Nodo(tipo='separatore')]


def _p_pagina_bianca(cx: Contesto, b: Blocco) -> bool:
    return b.props.get('break-before') == 'page'


def _r_pagina_bianca(cx: Contesto, b: Blocco) -> list[Nodo]:
    return [Nodo(tipo='paginaBianca')]


def _p_paragrafo(cx: Contesto, b: Blocco) -> bool:
    return True


def _r_paragrafo(cx: Contesto, b: Blocco) -> list[Nodo]:
    if cx.ultimo_strutturale == 'capitolo':
        return [Nodo(tipo='guida', runs=b.runs, livello=1)]
    if cx.ultimo_strutturale in ('capitoloNN', 'sezione'):
        return [Nodo(tipo='guida', runs=b.runs, livello=2)]
    return [Nodo(tipo='paragrafo', runs=b.runs)]


REGOLE: list[tuple[str, object, object]] = [
    ('scarta-vuoto', _p_scarta_vuoto, _r_scarta_vuoto),
    ('didascalia-assorbita', _p_assorbito, _r_assorbito),
    ('indice', _p_indice, _r_indice),
    ('copertina', _p_copertina, _r_copertina),
    ('capitolo', _p_capitolo, _r_capitolo),
    ('figura-senza-testo', _p_figura_senza_testo, _r_figura),
    ('front-matter-titolo', _p_front_titolo, _r_front_titolo),
    ('front-matter-aforisma', _p_aforisma, _r_aforisma),
    ('front-matter-avviso', _p_avviso, _r_avviso),
    ('cornice-figura', _p_cornice, _r_cornice),
    ('sezione-h', _p_sezione_h, _r_sezione_h),
    ('sezione-bold', _p_sezione_bold, _r_sezione_bold),
    ('riquadro', _p_riquadro, _r_riquadro),
    ('citazione', _p_citazione, _r_citazione),
    ('figura-con-testo', _p_figura_con_testo, _r_figura),
    ('elenco', _p_elenco, _r_elenco),
    ('tabella', _p_tabella, _r_tabella),
    ('separatore', _p_separatore, _r_separatore),
    ('pagina-bianca', _p_pagina_bianca, _r_pagina_bianca),
    ('paragrafo', _p_paragrafo, _r_paragrafo),
]


class Classificatore:
    """Applica REGOLE in ordine di documento: vince la prima `prova` vera."""

    def __init__(self, stili: Stili, blocchi: list[Blocco]):
        self.cx = Contesto(blocchi=blocchi, stili=stili)

    def classifica(self) -> list[Nodo]:
        cx = self.cx
        nodi: list[Nodo] = []
        while cx.i < len(cx.blocchi):
            inizio = cx.i
            blocco = cx.blocchi[inizio]
            cx.salta = None
            for nome, prova, rendi in REGOLE:
                if not prova(cx, blocco):
                    continue
                prodotti = rendi(cx, blocco) or []
                for nodo in prodotti:
                    _conta(cx.stat, nodo)
                    if nodo.tipo != 'separatore':
                        cx.ultimo_strutturale = nodo.tipo
                if prodotti:
                    cx.classificati += 1
                nodi.extend(prodotti)
                break
            else:
                raise ErroreConversione('nessuna regola per il blocco %r' % blocco.testo[:60])
            cx.i = cx.salta if cx.salta is not None else inizio + 1
        return nodi


def _conta(stat: collections.Counter, nodo: Nodo) -> None:
    stat[nodo.tipo] += 1
    for voce in nodo.voci:
        for figlio in voce:
            _conta(stat, figlio)


# ==========================================================================
# fine delle regole specifiche del libro
# ==========================================================================


# ------------------------------------------------------------- tipografia

MAPPA_TIPOGRAFICA = (
    ('\u2014', '---'),
    ('\u2013', '--'),
    ('\u2019', "'"),
    ('\u2018', "'"),
    ('\u201c', '``'),
    ('\u201d', "''"),
    ('\u00ab', r'\guillemotleft{}'),
    ('\u00bb', r'\guillemotright{}'),
    ('\u00b0', r'\textdegree{}'),
    ('\u2193', r'$\downarrow$'),
    ('\u2794', r'$\rightarrow$'),
)

ESCAPES_LATEX = {
    '\\': r'\textbackslash{}',
    '{': r'\{',
    '}': r'\}',
    '$': r'\$',
    '&': r'\&',
    '#': r'\#',
    '%': r'\%',
    '_': r'\_',
    '~': r'\textasciitilde{}',
    '^': r'\textasciicircum{}',
}
RIC_ESCAPE = re.compile(r'[\\{}$&#%_~^]')
RIC_SPAZI_MULTI = re.compile(r'  +')


class Tipografo:
    """Escaping LaTeX e mappa tipografica, con contatori per il report."""

    def __init__(self) -> None:
        self.stat: collections.Counter = collections.Counter()

    def prepara(self, testo: str) -> str:
        if '  ' in testo:
            self.stat['spazi collassati'] += len(RIC_SPAZI_MULTI.findall(testo))
        return RIC_ESCAPE.sub(self._escape, RIC_SPAZI_MULTI.sub(' ', testo))

    def _escape(self, m: re.Match) -> str:
        self.stat['caratteri escapati'] += 1
        return ESCAPES_LATEX[m.group(0)]

    def mappa(self, testo: str, stato_quote: list[int]) -> str:
        for prima, dopo in MAPPA_TIPOGRAFICA:
            if prima in testo:
                self.stat['mappa %s' % prima] += testo.count(prima)
                testo = testo.replace(prima, dopo)
        if '"' in testo:
            fuori: list[str] = []
            for indice_carattere, carattere in enumerate(testo):
                if carattere != '"':
                    fuori.append(carattere)
                    continue
                indice = stato_quote[0]
                stato_quote[0] += 1
                spaiata = stato_quote[1] % 2 == 1 and indice == stato_quote[1] - 1
                if spaiata:
                    prima_del_apice = (testo[indice_carattere - 1] if indice_carattere
                                       else stato_quote[2])
                    apre = (not prima_del_apice or prima_del_apice.isspace()
                            or prima_del_apice in '(:«')
                    self.stat['virgolette dritte spaiate'] += 1
                    fuori.append('``' if apre else "''")
                elif indice % 2 == 0:
                    self.stat['virgolette dritte'] += 1
                    fuori.append('``')
                else:
                    fuori.append("''")
            stato_quote[2] = testo[-1]
            testo = ''.join(fuori)
        elif testo:
            stato_quote[2] = testo[-1]
        return testo

    def verifica_caratteri(self, testo: str, contesto: str) -> None:
        for carattere in testo:
            if ord(carattere) > 255:
                raise ErroreCarattere('carattere non mappabile U+%04X %r in %s'
                                      % (ord(carattere), carattere, contesto))


class RendererLaTeX:
    """Stadio 3: IR del libro -> LaTeX per il template di latex_book_style."""

    def __init__(self, larghezza_testo_cm: float = LARGHEZZA_TESTO_CM_PREDEFINITA):
        self.tip = Tipografo()
        self.campioni: dict[str, str] = {}
        self.larghezza_testo_cm = larghezza_testo_cm
        self.capitoli_resi = 0

    def rendi(self, nodi: list[Nodo]) -> str:
        blocchi: list[str] = []
        for nodo in nodi:
            for pezzo in self._nodo(nodo):
                if pezzo.strip():
                    blocchi.append(pezzo)
                    self.campioni.setdefault(nodo.tipo, ' '.join(pezzo.split())[:120])
        return '\n\n'.join(blocchi) + '\n' if blocchi else ''

    def rendi_solo_testo(self, nodo: Nodo) -> str:
        """Testo inline di un nodo reso fuori dai file di contenuto (es. il colophon)."""
        testo = self._inline(nodo.runs, self._contesto(nodo))
        if testo:
            self.campioni.setdefault(nodo.tipo, ' '.join(testo.split())[:120])
        return testo

    # ---- inline

    def _inline(self, runs: list[Run], contesto: str) -> str:
        if not runs:
            return ''
        stato = [0, ''.join(r.testo for r in runs).count('"'), '']
        pezzi: list[str] = []
        for run in runs:
            testo = self.tip.mappa(self.tip.prepara(run.testo), stato)
            if not pezzi:
                testo = testo.lstrip(' ')
            if not testo:
                continue
            self.tip.verifica_caratteri(testo, contesto)
            if run.link:
                testo = r'\href{%s}{%s}' % (run.link, testo)
            if run.grassetto:
                testo = r'\textbf{%s}' % testo
            if run.corsivo:
                testo = r'\emph{%s}' % testo
            if run.sottolineato:
                testo = r'\underline{%s}' % testo
            if run.maiuscoletto:
                testo = r'\textsc{%s}' % testo
            if run.apice:
                testo = r'\textsuperscript{%s}' % testo
            if run.pedice:
                testo = r'\textsubscript{%s}' % testo
            pezzi.append(testo)
        return ''.join(pezzi).rstrip()

    def _titolo(self, testo: str) -> str:
        return self._inline([Run(testo=testo)], 'titolo %r' % testo[:40])

    def _contesto(self, nodo: Nodo) -> str:
        return '%s %r' % (nodo.tipo, ''.join(r.testo for r in nodo.runs).strip()[:48])

    # ---- blocchi

    def _nodo(self, nodo: Nodo) -> list[str]:
        tipo = nodo.tipo
        if tipo == 'capitolo':
            self.capitoli_resi += 1
            titolo = self._titolo(nodo.titolo)
            if nodo.numero is not None and nodo.numero != self.capitoli_resi:
                self.capitoli_resi = nodo.numero
                return [r'\capitoloNumerato{%d}{%s}' % (nodo.numero, titolo)]
            return [r'\chapter{%s}' % titolo]
        if tipo == 'capitoloNN':
            return [r'\capitoloSenzaNumero{%s}' % self._titolo(nodo.titolo)]
        if tipo == 'sezione':
            comando = {1: 'section', 2: 'subsection', 3: 'subsubsection'}.get(
                nodo.livello, 'subsubsection')
            return [r'\%s{%s}' % (comando, self._titolo(nodo.titolo))]
        if tipo == 'paragrafo':
            testo = self._inline(nodo.runs, self._contesto(nodo))
            return [testo] if testo else []
        if tipo == 'guida':
            return [self._guida(nodo)]
        if tipo == 'avviso':
            return [r'\avviso{%s}' % self._inline(nodo.runs, self._contesto(nodo))]
        if tipo == 'separatore':
            return [r'\separatore']
        if tipo == 'paginaBianca':
            return [r'\clearpage']
        if tipo == 'riquadro':
            return [r'\begin{riquadro}{%s}' % self._titolo(nodo.etichetta),
                    self._inline(nodo.runs, self._contesto(nodo)),
                    r'\end{riquadro}']
        if tipo in ('citazione', 'aforisma'):
            return [r'\begin{%s}{%s}' % (tipo, self._titolo(nodo.fonte)),
                    self._inline(nodo.runs, self._contesto(nodo)),
                    r'\end{%s}' % tipo]
        if tipo == 'figura':
            return self._figura(nodo)
        if tipo == 'elenco':
            return self._elenco(nodo)
        if tipo == 'tabella':
            return self._tabella(nodo)
        raise ErroreConversione('tipo di nodo non reso: %r' % tipo)

    def _guida(self, nodo: Nodo) -> str:
        if nodo.livello == 1:
            testo = ''.join(r.testo for r in nodo.runs)
            inizio = len(testo) - len(testo.lstrip(' '))
            if inizio < len(testo) and testo[inizio].isalpha():
                lettera = self._inline([Run(testo=testo[inizio])], 'capolettera')
                resto = self._inline(_senza_prefisso(nodo.runs, inizio + 1), self._contesto(nodo))
                return r'\paragrafoCapolettera{%s}{%s}' % (lettera, resto)
        return r'\paragrafoGuida{%s}' % self._inline(nodo.runs, self._contesto(nodo))

    def _frazione(self, nodo: Nodo) -> str:
        rapporto = (nodo.larghezza_cm or self.larghezza_testo_cm) / self.larghezza_testo_cm
        return '%.2f' % max(0.1, min(1.0, rapporto))

    def rendi_copertina(self, nodo: Nodo) -> str:
        """La fotografia di apertura sta subito dopo il frontespizio, non dopo l'indice."""
        return (r'\clearpage\thispagestyle{empty}\figurainline{immagini/%s}{%s}\clearpage'
                % (nodo.file, self._frazione(nodo)))

    def _figura(self, nodo: Nodo) -> list[str]:
        percorso = 'immagini/%s' % nodo.file
        if nodo.in_linea:
            corpo = self._inline(nodo.runs, self._contesto(nodo))
            pezzi = [corpo] if corpo else []
            pezzi.append(r'\figurainline{%s}{%s}' % (percorso, self._frazione(nodo)))
            return pezzi
        didascalia = r'[%s]' % self._titolo(nodo.didascalia) if nodo.didascalia else ''
        return [r'\figura%s{%s}{%s}' % (didascalia, percorso, self._frazione(nodo))]

    def _elenco(self, nodo: Nodo) -> list[str]:
        ambiente = 'elencoNumerato' if nodo.ordinato else 'elenco'
        righe = [r'\begin{%s}' % ambiente]
        for voce in nodo.voci:
            if not voce:
                righe.append(r'\item')
                continue
            prima, resto = voce[0], voce[1:]
            if prima.tipo == 'paragrafo':
                righe.append(r'\item %s' % self._inline(prima.runs, 'voce di elenco'))
            else:
                righe.append(r'\item')
                resto = voce
            for figlio in resto:
                righe.extend(self._nodo(figlio))
        righe.append(r'\end{%s}' % ambiente)
        return ['\n'.join(righe)]

    def _cella(self, runs: list[Run], intestazione: bool) -> str:
        testo = re.sub(r'\s([:;?!])', r'~\1', self._inline(runs, 'cella di tabella'))
        if intestazione:
            return r'\intestazione{%s}' % testo
        return testo

    def _tabella(self, nodo: Nodo) -> list[str]:
        colspec = ' '.join(['X'] * max(1, nodo.colonne))
        righe = [r'\begin{tabellacontesto}{%s}{%s}' % (self._titolo(nodo.titolo), colspec),
                 r'\toprule']
        for indice, riga in enumerate(nodo.righe):
            intestazione = indice < nodo.intestazioni
            if indice and indice == nodo.intestazioni:
                righe.append(r'\midrule')
            celle = [self._cella(c, intestazione) for c in riga]
            while len(celle) < nodo.colonne:
                celle.append(r'\intestazione{}' if intestazione else '')
            prefisso = r'\rowcolor{rigatabella} ' if intestazione else ''
            righe.append(prefisso + ' & '.join(celle[:nodo.colonne]) + r' \\')
        righe += [r'\bottomrule', r'\end{tabellacontesto}']
        return ['\n'.join(righe)]


# ------------------------------------------------------------- immagini


def itera_nodi(nodi: list[Nodo]):
    for nodo in nodi:
        yield nodo
        for voce in nodo.voci:
            yield from itera_nodi(voce)


def prepara_immagini(nodi: list[Nodo], sorgente: SorgenteODT, cartella: Path,
                     dpi: int) -> tuple[dict[str, str], list[str]]:
    """Copia in `cartella` le immagini referenziate: EXIF applicato, lato max a `dpi`."""
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ErroreConversione('Pillow non disponibile: %s' % exc)

    cartella.mkdir(parents=True, exist_ok=True)
    for vecchia in cartella.glob('fig-*'):
        if vecchia.is_file():
            vecchia.unlink()
    mappa: dict[str, str] = {}
    avvisi: list[str] = []
    for nodo in itera_nodi(nodi):
        if nodo.tipo != 'figura' or not nodo.file:
            continue
        href = nodo.file
        if href not in mappa:
            if href.startswith(('http://', 'https://')):
                raise ErroreConversione('immagine remota non incorporabile: %s' % href)
            if not sorgente.esiste(href):
                raise ErroreConversione('immagine referenziata ma assente: %s' % href)
            estensione = (Path(href).suffix or '.png').lower()
            nome = 'fig-%02d%s' % (len(mappa) + 1, estensione)
            destinazione = cartella / nome
            max_px = (nodo.larghezza_cm or LARGHEZZA_TESTO_CM_PREDEFINITA) / CM_PER_INCH * dpi
            with sorgente.apri(href) as fh:
                dati = fh.read()
            with Image.open(io.BytesIO(dati)) as immagine:
                try:
                    orientamento = immagine.getexif().get(274, 1) or 1
                except Exception:
                    orientamento = 1
                ridurre = immagine.width > max_px
                if orientamento == 1 and not ridurre:
                    destinazione.write_bytes(dati)
                elif immagine.format not in ('JPEG', 'PNG'):
                    destinazione.write_bytes(dati)
                    avvisi.append("formato %s non ricodificabile per %s: copiato senza "
                                  "rotazione EXIF ne' ridimensionamento" % (immagine.format, href))
                else:
                    orientata = ImageOps.exif_transpose(immagine)
                    if ridurre:
                        fattore = max_px / orientata.width
                        orientata = orientata.resize(
                            (max(1, round(orientata.width * fattore)),
                             max(1, round(orientata.height * fattore))), Image.LANCZOS)
                    if immagine.format == 'JPEG':
                        orientata.convert('RGB').save(destinazione, 'JPEG', quality=88,
                                                      optimize=True)
                    else:
                        orientata.save(destinazione, 'PNG', optimize=True)
            mappa[href] = nome
        nodo.file = mappa[href]
    return mappa, avvisi


# ------------------------------------------------------ stile e file finali


def carica_modulo_stile():
    try:
        import latex_book_style  # type: ignore
    except ImportError as exc:
        raise ErroreModuloStile(ERRORE_MODULO_STILE % (exc, Path(__file__).resolve().parent))
    return latex_book_style


def scrivi_stile(out: Path, meta: dict) -> tuple[str, str]:
    """Scrive stile-libro.tex. Ritorna (testo scritto, messaggio; testo vuoto se non scritto)."""
    try:
        modulo = carica_modulo_stile()
    except ErroreModuloStile as exc:
        return '', str(exc)
    if not hasattr(modulo, 'render_template'):
        return '', 'ERRORE: latex_book_style.py non definisce render_template(meta)'
    try:
        testo = modulo.render_template(meta)
    except Exception as exc:
        return '', 'ERRORE: latex_book_style.render_template() ha fallito: %s' % exc
    if not isinstance(testo, str) or not testo.strip():
        return '', 'ERRORE: latex_book_style.render_template() non ha restituito LaTeX'
    (out / 'stile-libro.tex').write_text(testo, encoding='utf-8', newline='\n')
    return testo, 'stile-libro.tex scritto (%d righe)' % testo.count('\n')


def scrivi_file_principale(out: Path, slug: str, stile: str, colophon: str, apertura: str,
                           ha_frontmateria: bool) -> None:
    """Il file principale segue la struttura imposta da latex_book_style."""
    righe: list[str] = [r'\input{stile-libro}']
    if r'\begin{document}' not in stile:
        righe.append(r'\begin{document}')
    righe.append(r'\Frontespizio')
    if colophon:
        righe.append(r'\PaginaColophon{%s}' % colophon)
    if apertura:
        righe.append(apertura)
    righe.append(r'\FrontMateria')
    if ha_frontmateria:
        righe.append(r'\input{frontmateria}')
    righe.append(r'\ApriCorpo')
    righe.append(r'\input{contenuto}')
    righe.append(r'\end{document}')
    (out / ('%s.tex' % slug)).write_text('\n'.join(righe) + '\n', encoding='utf-8', newline='\n')


def scrivi_compila(out: Path, slug: str) -> None:
    testo = '\n'.join([
        '@echo off',
        'cd /d "%~dp0"',
        'pdflatex -interaction=nonstopmode -halt-on-error "%s.tex"' % slug,
        'pdflatex -interaction=nonstopmode -halt-on-error "%s.tex"' % slug,
        'pdflatex -interaction=nonstopmode -halt-on-error "%s.tex"' % slug,
        '',
    ])
    (out / 'compila.bat').write_text(testo, encoding='utf-8', newline='\r\n')


def slug_da_titolo(titolo: str) -> str:
    normalizzato = unicodedata.normalize('NFKD', titolo)
    senza_accenti = ''.join(c for c in normalizzato if not unicodedata.combining(c))
    parole = re.findall(r'[A-Za-z0-9]+', senza_accenti)
    return ''.join(p[:1].upper() + p[1:] for p in parole) or 'Libro'


# --------------------------------------------------------- controlli/report

RIC_BEGIN = re.compile(r'\\begin\{([A-Za-z]+)\}')
RIC_END = re.compile(r'\\end\{([A-Za-z]+)\}')
RIC_CHAPTER = re.compile(r'^\\chapter\{', re.MULTILINE)


def controlla_tex(nome: str, testo: str) -> tuple[list[str], dict]:
    """Verifica ambienti bilanciati, righe vuote fuori dai blocchi, caratteri non Latin-1."""
    problemi: list[str] = []
    pila: list[str] = []
    profondita = 0
    conteggi: collections.Counter = collections.Counter()

    def chiudi_record(record: list[str], prof: int) -> None:
        if record and prof == 0 and len(record) > 1 and '\\begin{' not in record[0]:
            problemi.append('%s: riga vuota dentro un paragrafo: %r' % (nome, record[0][:70]))

    record: list[str] = []
    prof_record = 0
    for riga in testo.split('\n'):
        if not riga.strip():
            chiudi_record(record, prof_record)
            record = []
            continue
        if not record:
            prof_record = profondita
        record.append(riga)
        for m in RIC_BEGIN.finditer(riga):
            pila.append(m.group(1))
            profondita += 1
            conteggi['\\begin{%s}' % m.group(1)] += 1
        for m in RIC_END.finditer(riga):
            if not pila or pila[-1] != m.group(1):
                problemi.append('%s: \\end{%s} senza \\begin corrispondente' % (nome, m.group(1)))
            else:
                pila.pop()
            profondita = max(0, profondita - 1)
            conteggi['\\end{%s}' % m.group(1)] += 1
    chiudi_record(record, prof_record)
    if pila:
        problemi.append('%s: ambienti non chiusi: %s' % (nome, ', '.join(pila)))
    if re.search(r'\n[ \t]*\n[ \t]*\n', testo):
        problemi.append('%s: due righe vuote consecutive' % nome)
    fuori_latin1 = sorted({c for c in testo if ord(c) > 255})
    if fuori_latin1:
        problemi.append('%s: caratteri fuori da Latin-1: %s'
                        % (nome, ' '.join('U+%04X' % ord(c) for c in fuori_latin1)))
    conteggi['chapter'] = len(RIC_CHAPTER.findall(testo))
    for comando in ('\\paragrafoCapolettera', '\\paragrafoGuida', '\\figura', '\\figurainline',
                    '\\textquotedbl{}', '\\capitoloSenzaNumero', '\\capitoloNumerato'):
        conteggi[comando] = testo.count(comando)
    return problemi, dict(conteggi)


RIC_TITOLO_CAPITOLO = re.compile(r'^\\chapter\{(.+)\}$', re.MULTILINE)
RIC_FONTE_TEX = re.compile(r'\\begin\{(aforisma|citazione)\}\{([^}]*)\}')
RIC_APICE_SPAIATO = re.compile(r'\\textquotedbl\{\}')


def titoli_ripetuti(contenuto: str, finestra: int = 600) -> list[str]:
    """Titoli di capitolo che ricompaiono come sezione subito dopo l'apertura."""
    ripetuti: list[str] = []
    for m in RIC_TITOLO_CAPITOLO.finditer(contenuto):
        titolo = m.group(1)
        coda = contenuto[m.end():m.end() + finestra]
        for comando in ('section', 'subsection', 'subsubsection'):
            if '\\%s{%s}' % (comando, titolo) in coda:
                ripetuti.append(titolo)
                break
    return ripetuti


def fonti_implausibili(testo: str) -> list[str]:
    """Attribuzioni di aforisma o citazione che sono un pezzo della frase, non un nome."""
    fuori: list[str] = []
    for ambiente, fonte in RIC_FONTE_TEX.findall(testo):
        if fonte and not nome_plausibile(fonte):
            fuori.append('%s{%s}' % (ambiente, fonte))
    return fuori


def aperture_capitoli(nodi: list[Nodo]) -> collections.Counter:
    """Come si apre il corpo di ogni capitolo, dopo il blocco del titolo."""
    esito: collections.Counter = collections.Counter()
    for i, nodo in enumerate(nodi):
        if nodo.tipo != 'capitolo':
            continue
        dopo = nodi[i + 1] if i + 1 < len(nodi) else None
        if dopo is None:
            esito['nessun blocco dopo il titolo'] += 1
        elif dopo.tipo != 'guida':
            esito['apertura non testuale (%s)' % dopo.tipo] += 1
        elif ''.join(r.testo for r in dopo.runs).lstrip()[:1].isalpha():
            esito['\\paragrafoCapolettera'] += 1
        else:
            esito['\\paragrafoGuida (inizio non alfabetico)'] += 1
    return esito


def raggruppa_avvisi(avvisi: list[str]) -> tuple[collections.Counter, dict[str, str]]:
    gruppi: collections.Counter = collections.Counter()
    esempi: dict[str, str] = {}
    for avviso in avvisi:
        chiave = avviso.split(':')[0] if ':' in avviso else avviso
        gruppi[chiave] += 1
        esempi.setdefault(chiave, avviso)
    return gruppi, esempi


def stampa_report(nodi: list[Nodo], contenuto: str, frontmateria: str, cx: Contesto,
                  mappa: dict[str, str], renderer: RendererLaTeX, statistiche: dict,
                  larghezza_testo: tuple, messaggi: list[str], file_scritti: dict,
                  blocchi_totali: int, stat_didascalie: collections.Counter,
                  elenchi_ereditati: int) -> None:
    problemi_c, conteggi = controlla_tex('contenuto.tex', contenuto)
    problemi_f, conteggi_f = controlla_tex('frontmateria.tex', frontmateria)
    problemi = problemi_c + problemi_f

    def ambienti(conteggi: dict) -> tuple[int, int]:
        return (sum(v for k, v in conteggi.items() if k.startswith('\\begin{')),
                sum(v for k, v in conteggi.items() if k.startswith('\\end{')))

    begin, fine = ambienti(conteggi)

    def w(*parti):
        print(*parti)

    def esito(condizione: bool) -> str:
        return 'OK ' if condizione else 'KO '

    w('=== REPORT CONVERSIONE ODT -> LATEX ===')
    w('nodi totali: %d' % sum(cx.stat.values()))
    for tipo, quanti in sorted(cx.stat.items(), key=lambda kv: (-kv[1], kv[0])):
        w('  %-14s %5d' % (tipo, quanti))
    w('blocchi scartati: %d' % sum(cx.scartati.values()))
    for motivo, quanti in sorted(cx.scartati.items(), key=lambda kv: (-kv[1], kv[0])):
        w('  %-30s %5d' % (motivo, quanti))
    contabilizzati = cx.classificati + cx.consumati + sum(cx.scartati.values())
    w('contabilita blocchi: letti %d = classificati %d + assorbiti %d + scartati %d'
      % (blocchi_totali, cx.classificati, cx.consumati, sum(cx.scartati.values())))
    w('immagini copiate: %d' % len(mappa))
    w('larghezza di testo ODT: %.2f cm (layout %s)' % larghezza_testo)
    w('file scritti: %s' % ', '.join('%s (%d righe)' % (n, r) for n, r in sorted(file_scritti.items())))
    w('caratteri non mappati: %d (un carattere fuori Latin-1 interrompe la conversione)'
      % sum(1 for c in contenuto + frontmateria if ord(c) > 255))
    w('escape tipografici: %s' % dict(sorted(renderer.tip.stat.items())))

    w()
    w('--- controlli riproducibili (criteri di successo) ---')
    for tipo, atteso in ATTESI_LIBRO.items():
        avuto = cx.stat.get(tipo, 0)
        w('[%s] %s: %d (atteso %d)' % (esito(avuto == atteso), tipo, avuto, atteso))
    dichiarate = statistiche.get('table')
    if dichiarate is not None:
        avuto = cx.stat.get('tabella', 0)
        w('[%s] tabella: %d (meta.xml ne dichiara %d)'
          % (esito(avuto == dichiarate), avuto, dichiarate))
    dichiarate = statistiche.get('image')
    if dichiarate is not None:
        w('[%s] immagini: %d (meta.xml ne dichiara %d)'
          % (esito(len(mappa) == dichiarate), len(mappa), dichiarate))
    w('[%s] \\chapter in contenuto.tex: %d (atteso %d)'
      % (esito(conteggi.get('chapter', 0) == ATTESI_LIBRO.get('capitolo', 0)),
         conteggi.get('chapter', 0), ATTESI_LIBRO.get('capitolo', 0)))
    w('[%s] tabellacontesto in contenuto.tex: %d'
      % (esito(conteggi.get('\\begin{tabellacontesto}', 0) == 26),
         conteggi.get('\\begin{tabellacontesto}', 0)))
    w('[%s] ambienti bilanciati in contenuto.tex: %d \\begin / %d \\end'
      % (esito(begin == fine and not any('corrispondente' in p or 'non chiusi' in p
                                         for p in problemi_c)), begin, fine))
    w('[%s] ambienti bilanciati in frontmateria.tex'
      % esito(not any('corrispondente' in p or 'non chiusi' in p for p in problemi_f)))
    w('[%s] righe vuote solo fra i blocchi'
      % esito(not any('riga vuota' in p or 'consecutive' in p for p in problemi)))
    w('[%s] nessun carattere fuori Latin-1'
      % esito(not any('Latin-1' in p for p in problemi)))
    w('[%s] contabilita blocchi: %d = %d' % (esito(contabilizzati == blocchi_totali),
                                             contabilizzati, blocchi_totali))
    ripetuti = titoli_ripetuti(contenuto)
    w('[%s] titoli di capitolo non ripetuti come sezione subito dopo: %d'
      % (esito(not ripetuti), len(ripetuti)))
    for titolo in ripetuti[:5]:
        w('  PROBLEMA: titolo ripetuto: %r' % titolo[:60])
    spaiati = len(RIC_APICE_SPAIATO.findall(contenuto + frontmateria))
    w('[%s] \\textquotedbl{} (virgolette dritte spaiate): %d' % (esito(spaiati == 0), spaiati))
    implausibili = fonti_implausibili(contenuto + frontmateria)
    w('[%s] attribuzioni di aforisma/citazione che non sono un nome: %d'
      % (esito(not implausibili), len(implausibili)))
    for fonte in implausibili[:5]:
        w('  PROBLEMA: attribuzione implausibile: %s' % fonte)
    figure = list(itera_nodi(nodi))
    tutte_figure = [n for n in figure if n.tipo == 'figura']
    con_didascalia = [n for n in tutte_figure if n.didascalia]
    w('figure: %d, con didascalia: %d, senza didascalia: %d'
      % (len(tutte_figure), len(con_didascalia), len(tutte_figure) - len(con_didascalia)))
    w('didascalie maiuscole: %s'
      % ', '.join('%s %d' % (k, v) for k, v in sorted(stat_didascalie.items())))
    w('aperture di capitolo: %s'
      % ', '.join('%s %d' % (k, v) for k, v in sorted(aperture_capitoli(nodi).items())))
    w('elenchi annidati senza stile proprio (ordinamento ereditato): %d' % elenchi_ereditati)
    for problema in problemi:
        w('  PROBLEMA: %s' % problema)

    w()
    w('--- un campione per tipo ---')
    for tipo in sorted(set(cx.stat) | {'capitolo', 'capitoloNN', 'sezione', 'paragrafo', 'guida',
                                       'elenco', 'tabella', 'figura', 'citazione', 'aforisma',
                                       'riquadro', 'avviso', 'separatore', 'paginaBianca'}):
        if not cx.stat.get(tipo):
            w('%-14s 0 (nessun campione: tipo assente dal documento)' % tipo)
        else:
            w('%-14s %s' % (tipo, renderer.campioni.get(tipo, '')[:120]))

    w()
    w('--- mappatura immagini ---')
    for href, nome in mappa.items():
        w('%-14s <- %s' % (nome, href))

    gruppi, esempi = raggruppa_avvisi(cx.avvisi + messaggi)
    if gruppi:
        w()
        w('--- avvisi (%d in totale) ---' % sum(gruppi.values()))
        for chiave, quanti in gruppi.most_common():
            w('  * %-44s %3d   es. %s' % (chiave, quanti, esempi[chiave][:88]))


# -------------------------------------------------------------------- CLI


def costruisci_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Converte un libro OpenDocument (.odt) in un libro LaTeX.')
    p.add_argument('libro', nargs='?', default=str(Path('Libri') / 'Ritorno alla vita.odt'),
                   help="file .odt oppure cartella gia' scompattata")
    p.add_argument('--out', default=None, help='cartella di uscita (default build/<slug>)')
    p.add_argument('--titolo', default=None)
    p.add_argument('--sottotitolo', default=None)
    p.add_argument('--autore', default=None)
    p.add_argument('--anno', default=None)
    p.add_argument('--editore', default='Edizione privata')
    p.add_argument('--collana', default='')
    p.add_argument('--formato', choices=('libro', 'a4'), default='libro')
    p.add_argument('--stile', choices=('classico', 'moderno'), default='classico')
    p.add_argument('--solo-template', action='store_true', help='scrive solo stile-libro.tex')
    p.add_argument('--dpi-immagini', type=int, default=300)
    p.add_argument('--report', action='store_true')
    return p


def main(argv: list[str] | None = None) -> int:
    for flusso in (sys.stdout, sys.stderr):
        try:
            flusso.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    args = costruisci_parser().parse_args(argv)
    titolo = args.titolo or 'Libro senza titolo'
    slug = slug_da_titolo(titolo)
    out = Path(args.out) if args.out else Path('build') / slug
    out.mkdir(parents=True, exist_ok=True)

    if args.solo_template:
        _, messaggio = scrivi_stile(out, {
            'titolo': titolo, 'sottotitolo': args.sottotitolo or '', 'autore': args.autore or '',
            'anno': args.anno or '', 'formato': args.formato, 'stile': args.stile,
            'editore': args.editore, 'collana': args.collana,
        })
        print(messaggio)
        return 0 if (out / 'stile-libro.tex').is_file() else 1

    try:
        sorgente = apri_sorgente(Path(args.libro))
        statistiche = statistiche_documento(sorgente)
        anno = args.anno or str(statistiche.get('data', ''))[:4] or ''
        meta = {
            'titolo': titolo,
            'sottotitolo': args.sottotitolo or '',
            'autore': args.autore or '',
            'anno': anno,
            'formato': args.formato,
            'stile': args.stile,
            'editore': args.editore,
            'collana': args.collana,
        }
        larghezza_testo = larghezza_testo_cm(sorgente)
        stili = Stili(sorgente)
        lettore = LettoreODT(sorgente, stili)
        blocchi = lettore.leggi()
        stat_didascalie = accoppia_didascalie(blocchi)
        classif = Classificatore(stili, blocchi)
        nodi = classif.classifica()
        classif.cx.avvisi.extend(lettore.avvisi)
        mappa, avvisi_immagini = prepara_immagini(nodi, sorgente, out / 'immagini',
                                                  args.dpi_immagini)
        classif.cx.avvisi.extend(avvisi_immagini)
        renderer = RendererLaTeX(larghezza_testo[0])

        apertura_nodo = nodi[0] if nodi and nodi[0].tipo == 'figura' else None
        taglio = next((i for i, n in enumerate(nodi) if n.tipo == 'capitolo'), len(nodi))
        nodi_front, nodi_corpo = nodi[:taglio], nodi[taglio:]
        if apertura_nodo is not None and apertura_nodo in nodi_front:
            nodi_front = [n for n in nodi_front if n is not apertura_nodo]
        colophon_nodo = next((n for n in nodi_front if n.tipo == 'avviso'), None)
        if colophon_nodo is not None:
            nodi_front = [n for n in nodi_front if n is not colophon_nodo]
        colophon = renderer.rendi_solo_testo(colophon_nodo) if colophon_nodo is not None else ''
        frontmateria = renderer.rendi(nodi_front)
        contenuto = renderer.rendi(nodi_corpo)
        apertura = renderer.rendi_copertina(apertura_nodo) if apertura_nodo is not None else ''
        (out / 'contenuto.tex').write_text(contenuto, encoding='utf-8', newline='\n')
        (out / 'frontmateria.tex').write_text(frontmateria, encoding='utf-8', newline='\n')
    except ErroreConversione as exc:
        print('%s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        return 1

    stile, messaggio = scrivi_stile(out, meta)
    messaggi = [messaggio]
    scrivi_file_principale(out, slug, stile, colophon, apertura, bool(frontmateria.strip()))
    scrivi_compila(out, slug)

    nomi_scritti = ('contenuto.tex', 'frontmateria.tex', 'stile-libro.tex',
                    '%s.tex' % slug, 'compila.bat')
    file_scritti = {nome: len((out / nome).read_text(encoding='utf-8').splitlines())
                    for nome in nomi_scritti if (out / nome).is_file()}
    (out / 'metadata.json').write_text(json.dumps({
        **{k: v for k, v in meta.items() if k != 'stile'},
        'stile_grafico': meta['stile'],
        'slug': slug,
        'sorgente': str(args.libro),
        'file_principale': '%s.tex' % slug,
        'file_frontmateria': 'frontmateria.tex',
        'file_contenuto': 'contenuto.tex',
        'file_stile': 'stile-libro.tex',
        'colophon': bool(colophon),
        'dpi_immagini': args.dpi_immagini,
        'larghezza_testo_cm': round(larghezza_testo[0], 3),
        'statistiche_documento': statistiche,
        'nodi': dict(classif.cx.stat),
        'blocchi_scartati': dict(classif.cx.scartati),
        'immagini': mappa,
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')

    if args.report:
        stampa_report(nodi, contenuto, frontmateria, classif.cx, mappa, renderer, statistiche,
                      larghezza_testo, messaggi, file_scritti, len(classif.cx.blocchi),
                      stat_didascalie, lettore.elenchi_ereditati)
    else:
        for m in messaggi:
            print(m)
        print('scritti: %s' % ', '.join(sorted(file_scritti)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
