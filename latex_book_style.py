"""Generatore del template LaTeX per un libro.

Produce `stile-libro.tex`: il preambolo completo (classe, geometria, font,
macro e ambienti) di un libro professionale in italiano, pronto da riusare su
qualunque altro testo. Il file generato viene incluso dal file principale:

    \\input{stile-libro}
    \\begin{document}
      \\Frontespizio
      \\FrontMateria
      ... contenuto ...
    \\end{document}

Uso da riga di comando:

    python latex_book_style.py --out stile-libro.tex \\
        --titolo "Ritorno alla Vita" --autore "Gianluca Viti" \\
        --formato libro --stile classico

Uso come modulo:

    import latex_book_style
    testo = latex_book_style.render_template(meta)

`meta` accetta le chiavi: titolo, sottotitolo, autore, anno, formato
(`libro` = 15,24x22,86 cm tascabile, `a4` = A4 fronte-retro), stile
(`classico` = Palatino, filetti sottili, verde bosco; `moderno` = titoli
senza grazie, riquadri pieni, verde acqua), immagine_copertina, nota_copyright,
editore, collana.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys

# --------------------------------------------------------------------------
# Formati pagina: opzioni di classe + geometria
# --------------------------------------------------------------------------

FORMATI = {
    "libro": {
        "opzioni": "11pt,twoside,openright",
        "geometria": (
            "paperwidth=152.4mm,paperheight=228.6mm,"
            "inner=20mm,outer=16mm,top=18mm,bottom=20mm,"
            "headsep=5mm,footskip=10mm"
        ),
        "interlinea": "1.07",
    },
    "a4": {
        "opzioni": "12pt,oneside,openany",
        "geometria": (
            "a4paper,inner=26mm,outer=26mm,top=26mm,bottom=28mm,"
            "headsep=7mm,footskip=12mm"
        ),
        "interlinea": "1.05",
    },
}

# --------------------------------------------------------------------------
# Stili tipografici: token sostituiti nel corpo del template
# --------------------------------------------------------------------------

STILI = {
    "classico": {
        "accento": "2F5138",
        "accento_chiaro": "E8F0E8",
        "filetto": "A8B8A4",
        "inchiostro": "1B1B1B",
        "testatina": "5C6459",
        "riga_tabella": "EDF2EC",
        "font_titoli": r"\rmfamily",
        "font_sezioni": r"\sffamily",
        "filetto_capitolo": r"\vspace{0.9ex}{\color{filetto}\rule{30mm}{0.5pt}}",
        "righello_sezione": r"{\color{filetto}\rule{14mm}{0.5pt}}",
        "riquadro": (
            "enhanced, breakable, colback=accento_chiaro!55, colframe=accento, "
            "colbacktitle=accento_chiaro!85, coltitle=accento, titlerule=0pt, "
            "boxrule=0pt, leftrule=2.4pt, arc=1pt, outer arc=1pt, "
            "left=9pt, right=9pt, top=6pt, bottom=7pt, "
            "before skip=11pt, after skip=11pt, "
            "fonttitle=\\sffamily\\bfseries\\footnotesize, "
            "title=#1"
        ),
        "copertina_riga": r"{\color{accento}\rule{36mm}{1pt}}",
    },
    "moderno": {
        "accento": "12706A",
        "accento_chiaro": "E2F1F0",
        "filetto": "9CC2BE",
        "inchiostro": "15191C",
        "testatina": "5A6A69",
        "riga_tabella": "E4F0EF",
        "font_titoli": r"\sffamily",
        "font_sezioni": r"\sffamily",
        "filetto_capitolo": r"\vspace{0.9ex}{\color{accento}\rule{\linewidth}{1.2pt}}",
        "righello_sezione": r"{\color{accento}\rule{14mm}{1.2pt}}",
        "riquadro": (
            "enhanced, breakable, colback=accento_chiaro!70, colframe=accento_chiaro!70, "
            "boxrule=0pt, arc=2pt, outer arc=2pt, "
            "left=9pt, right=9pt, top=7pt, bottom=7pt, "
            "before skip=11pt, after skip=11pt, "
            "fonttitle=\\sffamily\\bfseries\\footnotesize\\color{white}, "
            "colbacktitle=accento, title=#1, "
            "attach boxed title to top left={xshift=6pt, yshift=-3pt}, "
            "boxed title style={arc=1pt, boxrule=0pt}"
        ),
        "copertina_riga": r"{\color{accento}\rule{\linewidth}{2pt}}",
    },
}

# --------------------------------------------------------------------------
# Corpo del template. §TOKEN§ viene sostituito; le graffe LaTeX restano intatte.
# --------------------------------------------------------------------------

CORPO = r"""% ============================================================================
%  stile-libro.tex  --  template LaTeX generato da latex_book_style.py
%  Libro    : §TITOLO§
%  Autore   : §AUTORE§
%  Formato  : §FORMATO_NOME§   (§FORMATO_DESC§)
%  Stile    : §STILE_NOME§
%  Generato : §DATA§
%
%  Compilazione consigliata (tre passate, per indice e riferimenti):
%      pdflatex <file>.tex   &&   pdflatex <file>.tex   &&   pdflatex <file>.tex
%  oppure:  latexmk -pdf <file>.tex
%  Motore: pdflatex. Non serve XeLaTeX/LuaLaTeX: i caratteri tipografici
%  (TeX Gyre Pagella/Heros) sono inclusi in ogni distribuzione TeX Live.
% ============================================================================

\documentclass[§OPZIONI_CLASSE§]{book}

% --- Motore, lingua, codifica -----------------------------------------------
\usepackage[T1]{fontenc}
\usepackage[utf8]{inputenc}
\usepackage[italian]{babel}

% --- Caratteri ---------------------------------------------------------------
\usepackage{tgpagella}                      % testo: Palatino (classico, caldo)
\usepackage{tgheros}                        % titoli e testatine: Helvetica
                                            % (nessuna opzione di scala: le
                                            %  dimensioni sono fissate a mano,
                                            %  cosi' il file compila su ogni
                                            %  versione di TeX Live e MiKTeX)
\usepackage{microtype}                      % giustificazione e spaziatura fini
\linespread{§INTERLINEA§}

% --- Pagina ------------------------------------------------------------------
\usepackage[§GEOMETRIA§]{geometry}
\setlength{\parindent}{1.2em}
\setlength{\parskip}{0pt}
\raggedbottom
\emergencystretch=2.5em
\clubpenalty=4000
\widowpenalty=4000
\displaywidowpenalty=3000
\renewcommand{\topfraction}{0.92}
\renewcommand{\bottomfraction}{0.7}
\renewcommand{\textfraction}{0.08}
\renewcommand{\floatpagefraction}{0.72}

% --- Colori ------------------------------------------------------------------
\usepackage{xcolor}
\definecolor{accento}{HTML}{§ACCENTO§}
\definecolor{accento_chiaro}{HTML}{§ACCENTO_CHIARO§}
\definecolor{filetto}{HTML}{§FILETTO§}
\definecolor{inchiostro}{HTML}{§INCHIOSTRO§}
\definecolor{testatina}{HTML}{§TESTATINA§}
\definecolor{rigatabella}{HTML}{§RIGA_TABELLA§}

% --- Tabelle, figure, elenchi ------------------------------------------------
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{tabularx}
%% Colonne X allineate a bandiera: nelle tabelle strette evita gli spazi
%% dilatati dalla giustificazione.
\renewcommand{\tabularxcolumn}[1]{>{\raggedright\arraybackslash}p{#1}}
\usepackage{array}
\usepackage{colortbl}
\usepackage{enumitem}
\usepackage[font=small,labelfont={sf,bf,color=accento},labelsep=period,%
            justification=raggedright,singlelinecheck=false]{caption}
\usepackage{needspace}
\usepackage{morefloats}
\extrafloats{500}          % il capitolo fotografico supera i 18 galleggianti
\usepackage{etoolbox}
\usepackage{tcolorbox}
\tcbuselibrary{breakable,skins}
\usepackage{csquotes}

% --- Titoli, indice, testatine ----------------------------------------------
\usepackage{titlesec}
\usepackage{tocloft}
\usepackage{fancyhdr}
\usepackage{setspace}
\usepackage{lettrine}
\usepackage{newunicodechar}
\newunicodechar{↓}{\ensuremath{\downarrow}}
\newunicodechar{➔}{\ensuremath{\rightarrow}}
\newunicodechar{→}{\ensuremath{\rightarrow}}
\newunicodechar{←}{\ensuremath{\leftarrow}}
\newunicodechar{≈}{\ensuremath{\approx}}
\newunicodechar{≥}{\ensuremath{\geq}}
\newunicodechar{≤}{\ensuremath{\leq}}
\newunicodechar{×}{\ensuremath{\times}}
\newunicodechar{✓}{\ensuremath{\checkmark}}

% --- Dati del libro ----------------------------------------------------------
\newcommand{\LibroTitolo}{§TITOLO§}
\newcommand{\LibroTitoloBreve}{§TITOLO_BREVE§}
\newcommand{\LibroSottotitolo}{§SOTTOTITOLO§}
\newcommand{\LibroAutore}{§AUTORE§}
\newcommand{\LibroAnno}{§ANNO§}
\newcommand{\LibroEditore}{§EDITORE§}
\newcommand{\LibroCollana}{§COLLANA§}
\newcommand{\LibroImmagineCopertina}{§IMMAGINE_COPERTINA§}

% ============================================================================
%  Apertura dei capitoli
% ============================================================================
\titleformat{\chapter}[display]
  {\normalfont§FONT_TITOLI§\bfseries\color{accento}}
  {\filright\sffamily\fontsize{8.5}{10}\selectfont
   \textls[130]{\MakeUppercase{Capitolo\ \thechapter}}}
  {1.1ex}
  {\filright\fontsize{25}{29}\selectfont\color{inchiostro}}
  [§FILETTO_CAPITOLO§]
\titleformat{name=\chapter,numberless}[display]
  {\normalfont§FONT_TITOLI§\bfseries\color{accento}}
  {}
  {0pt}
  {\filright\fontsize{23}{27}\selectfont\color{inchiostro}}
  [§FILETTO_CAPITOLO§]
\titlespacing*{\chapter}{0pt}{-14pt}{34pt}

% ============================================================================
%  Sezioni
% ============================================================================
\titleformat{\section}
  {\normalfont§FONT_SEZIONI§\bfseries\color{accento}\fontsize{14.5}{17.5}\selectfont}
  {}{0pt}{§RIGHELLO_SEZIONE§\\[0.5ex]}
\titlespacing*{\section}{0pt}{2.6ex plus 1ex minus .2ex}{1.4ex plus .2ex}
\titleformat{\subsection}
  {\normalfont§FONT_SEZIONI§\bfseries\color{inchiostro}\fontsize{12.5}{15}\selectfont}
  {}{0pt}{}
\titlespacing*{\subsection}{0pt}{2.2ex plus 1ex minus .2ex}{1.0ex plus .2ex}
\titleformat{\subsubsection}
  {\normalfont§FONT_SEZIONI§\bfseries\color{testatina}\fontsize{11}{13.5}\selectfont}
  {}{0pt}{}
\titlespacing*{\subsubsection}{0pt}{1.8ex plus .8ex minus .2ex}{0.8ex plus .2ex}
\setcounter{secnumdepth}{0}      % i titoli del libro portano gia' la loro numerazione
\setcounter{tocdepth}{1}         % indice: capitoli e sezioni; 0 per i soli capitoli

% ============================================================================
%  Testatine e piedi
% ============================================================================
\pagestyle{fancy}
\fancyhf{}
\renewcommand{\headrulewidth}{0.4pt}
\renewcommand{\footrulewidth}{0pt}
\fancyhead[LE]{\sffamily\fontsize{8}{9}\selectfont\color{testatina}%
  \textls[60]{\MakeUppercase{\LibroTitoloBreve}}}
\fancyhead[RO]{\sffamily\fontsize{8}{9}\selectfont\color{testatina}%
  \nouppercase{\leftmark}}
\fancyfoot[C]{\sffamily\fontsize{9}{10}\selectfont\color{testatina}\thepage}
\fancypagestyle{plain}{%
  \fancyhf{}%
  \renewcommand{\headrulewidth}{0pt}%
  \fancyfoot[C]{\sffamily\fontsize{9}{10}\selectfont\color{testatina}\thepage}%
}
\renewcommand{\chaptermark}[1]{\markboth{\thechapter.\ #1}{}}

%% Le pagine bianche inserite da \cleardoublepage restano davvero bianche,
%% senza testatina e senza numero di pagina.
\let\filettoCleardoublepage\cleardoublepage
\renewcommand{\cleardoublepage}{\clearpage{\pagestyle{empty}\filettoCleardoublepage}}

% ============================================================================
%  Indice generale
% ============================================================================
\renewcommand{\contentsname}{Indice}
\renewcommand{\cftchapfont}{\sffamily\bfseries\normalsize}
\renewcommand{\cftchappagefont}{\sffamily\bfseries}
\renewcommand{\cftchapleader}{\hfill}
\setlength{\cftbeforechapskip}{7pt}
\renewcommand{\cfttoctitlefont}{\sffamily\bfseries\Large\color{accento}}
\renewcommand{\cftaftertoctitle}{%
  \par\vspace{0.6ex}{\color{filetto}\rule{30mm}{0.5pt}}\par\vspace{1.4ex}}
\renewcommand{\cftlottitlefont}{\sffamily\bfseries\Large\color{accento}}
\renewcommand{\cftloftitlefont}{\sffamily\bfseries\Large\color{accento}}

% ============================================================================
%  Titolo, colophon, materia iniziale
% ============================================================================
\newcommand{\Frontespizio}{%
  \pagenumbering{roman}%
  \pagestyle{empty}%
  \thispagestyle{empty}%
  \begin{center}%
  \vspace*{1.9cm}%
  §COPERTINA_RIGA§\par
  \vspace{1.5cm}%
  {§FONT_TITOLI§\fontsize{31}{35}\selectfont\bfseries\color{inchiostro}%
   \LibroTitolo\par}%
  \ifstrempty{§SOTTOTITOLO§}{}{%
    \vspace{0.8cm}%
    {\itshape\large\color{testatina}\LibroSottotitolo\par}}%
  \vfill
  {\sffamily\fontsize{14}{17}\selectfont\color{inchiostro}\LibroAutore\par}%
  \vspace{0.5cm}%
  {\color{filetto}\rule{22mm}{0.5pt}}\par
  \vspace{0.9cm}%
  {\sffamily\fontsize{10}{12}\selectfont\color{testatina}%
   \ifstrempty{§COLLANA§}{}{\LibroCollana\\[0.3ex]}\LibroEditore\par}%
  \vspace{1.2cm}%
  {\sffamily\fontsize{10}{12}\selectfont\color{testatina}\LibroAnno\par}%
  \end{center}%
  \clearpage}

\newcommand{\PaginaColophon}[1]{%
  \thispagestyle{empty}%
  \null\vfill
  \begin{center}%
    \begin{minipage}{0.78\linewidth}%
      \centering\sffamily\fontsize{8}{10.5}\selectfont\color{testatina}%
      #1%
    \end{minipage}%
  \end{center}%
  \vfill\null
  \clearpage}

\newcommand{\FrontMateria}{%
  \cleardoublepage
  \pagestyle{plain}%
  \tableofcontents
  \ifElencoTabelle\cleardoublepage\listoftables\fi
  \ifElencoFigure\cleardoublepage\listoffigures\fi
  \cleardoublepage}

\newif\ifElencoTabelle
\newif\ifElencoFigure
\ElencoTabellefalse
\ElencoFigurefalse

\newcommand{\ApriCorpo}{%
  \cleardoublepage
  \pagenumbering{arabic}%
  \pagestyle{fancy}%
  \setcounter{chapter}{0}%
  \setcounter{table}{0}%
  \setcounter{figure}{0}}

% ============================================================================
%  Struttura narrativa
% ============================================================================
\newcommand{\capitoloSenzaNumero}[1]{%
  \chapter*{#1}%
  \addcontentsline{toc}{chapter}{#1}%
  \markboth{#1}{}}

\newcommand{\capitoloNumerato}[2]{%
  \setcounter{chapter}{#1}%
  \addtocounter{chapter}{-1}%
  \chapter{#2}}

%% Primo paragrafo di un capitolo o di una sezione: rientro annullato.
\newcommand{\paragrafoGuida}[1]{\noindent #1\par}

%% Capolettera decorativo (il secondo argomento e' il resto del paragrafo).
\newcommand{\paragrafoCapolettera}[2]{%
  \noindent\lettrine[lines=2, loversize=0.06, findent=1.6pt, nindent=0pt]{#1}{}#2\par}

%% Riposo di scena.
\newcommand{\separatore}{%
  \par\addvspace{10pt}%
  \begin{center}\color{accento}\fontsize{11}{11}\selectfont
  *\hspace{0.9em}*\hspace{0.9em}*\end{center}%
  \addvspace{10pt}\par}

%% Nota breve centrata (pagina di copyright, avvertenze d'autore).
\newcommand{\avviso}[1]{%
  \par\addvspace{8pt}%
  \begin{center}\begin{minipage}{0.82\linewidth}\centering
  \sffamily\fontsize{8.5}{11}\selectfont\color{testatina}#1%
  \end{minipage}\end{center}%
  \addvspace{8pt}\par}

% ============================================================================
%  Elenchi
% ============================================================================
\newlist{elenco}{itemize}{4}
\setlist[elenco,1]{label=\textcolor{accento}{\textbullet}, leftmargin=1.5em,
  topsep=0.5ex, itemsep=0.35ex, parsep=0.2ex}
\setlist[elenco,2]{label=\textcolor{accento}{\textendash}, leftmargin=1.4em,
  topsep=0.35ex, itemsep=0.25ex, parsep=0.2ex}
\setlist[elenco,3]{label=\textcolor{testatina}{\textasteriskcentered}, leftmargin=1.3em,
  topsep=0.3ex, itemsep=0.2ex, parsep=0.15ex}
\setlist[elenco,4]{label=\textcolor{testatina}{\textperiodcentered}, leftmargin=1.2em,
  topsep=0.3ex, itemsep=0.2ex, parsep=0.15ex}
\newlist{elencoNumerato}{enumerate}{4}
\setlist[elencoNumerato,1]{label=\textcolor{accento}{\sffamily\bfseries\arabic*.},
  leftmargin=1.9em, topsep=0.5ex, itemsep=0.35ex, parsep=0.2ex}
\setlist[elencoNumerato,2]{label=\textcolor{accento}{\sffamily\bfseries\alph*.},
  leftmargin=1.7em, topsep=0.35ex, itemsep=0.25ex, parsep=0.2ex}
\setlist[elencoNumerato,3]{label=\textcolor{accento}{\sffamily\bfseries\roman*.},
  leftmargin=1.6em, topsep=0.3ex, itemsep=0.2ex, parsep=0.15ex}
\setlist[elencoNumerato,4]{label=\textcolor{accento}{\sffamily\bfseries\Alph*.},
  leftmargin=1.5em, topsep=0.3ex, itemsep=0.2ex, parsep=0.15ex}
\setlist[itemize]{label=\textcolor{accento}{\textbullet}, leftmargin=1.5em,
  topsep=0.5ex, itemsep=0.35ex, parsep=0.2ex}
\setlist[enumerate]{label=\textcolor{accento}{\sffamily\bfseries\arabic*.},
  leftmargin=1.9em, topsep=0.5ex, itemsep=0.35ex, parsep=0.2ex}

% ============================================================================
%  Citazioni e aforismi
% ============================================================================
\NewDocumentEnvironment{citazione}{m}{%
  \par\addvspace{7pt}%
  \begin{list}{}{%
    \setlength{\leftmargin}{1.7em}\setlength{\rightmargin}{1.1em}%
    \setlength{\topsep}{0pt}\setlength{\parsep}{0pt}%
    \setlength{\listparindent}{1.2em}\setlength{\itemindent}{0pt}}%
  \item\relax\small\itshape\color{inchiostro}%
}{%
  \ifstrempty{#1}{}{\par\addvspace{3pt}%
    \raggedleft\normalfont\sffamily\fontsize{8.5}{10}\selectfont
    \color{testatina}\textemdash\ \MakeUppercase{#1}\par}%
  \end{list}\addvspace{7pt}}

\NewDocumentEnvironment{aforisma}{m}{%
  \par\addvspace{13pt}%
  \begin{center}\begin{minipage}{0.86\linewidth}\centering
  \color{accento}\fontsize{27}{27}\selectfont\textquotedblleft\par
  \vspace{-9pt}%
  \itshape\fontsize{12.5}{16.5}\selectfont\color{inchiostro}%
}{%
  \par\vspace{5pt}%
  \ifstrempty{#1}{}{\normalfont\sffamily\fontsize{8.5}{10}\selectfont
    \color{testatina}\textls[70]{\MakeUppercase{#1}}\par}%
  \end{minipage}\end{center}%
  \addvspace{13pt}}

% ============================================================================
%  Riquadri (sintesi, principi, note dell'autore)
% ============================================================================
\newtcolorbox{riquadro}[1]{§RIQUADRO_OPZIONI§}

% ============================================================================
%  Tabelle
% ============================================================================
\captionsetup[table]{skip=4pt, position=top}
\newcommand{\intestazione}[1]{\textbf{\sffamily\fontsize{9}{11}\selectfont #1}}
\NewDocumentEnvironment{tabellacontesto}{m m +b}{%
  \par\addvspace{11pt}%
  \begin{center}%
  \begin{minipage}{\linewidth}%
  \ifstrempty{#1}{}{\captionof{table}{#1}}%
  \sffamily\fontsize{9.5}{12}\selectfont
  \renewcommand{\arraystretch}{1.22}%
  \setlength{\tabcolsep}{5pt}%
  \begin{tabularx}{\linewidth}{#2}%
  #3%
  \end{tabularx}%
  \end{minipage}%
  \end{center}%
  \addvspace{11pt}\par}{}

% ============================================================================
%  Figure
% ============================================================================
\newcommand{\figura}[3][]{%
  \begin{figure}[!htbp]%
  \centering
  \includegraphics[width=#3\linewidth,height=0.84\textheight,keepaspectratio]{#2}%
  \ifstrempty{#1}{}{\caption{#1}}%
  \end{figure}}

\newcommand{\figurainline}[2]{%
  \par\addvspace{6pt}%
  \begin{center}%
  \includegraphics[width=#2\linewidth,height=0.86\textheight,keepaspectratio]{#1}%
  \end{center}%
  \addvspace{6pt}\par}

% ============================================================================
%  Riferimenti e metadati del PDF
% ============================================================================
\usepackage[hidelinks,unicode,%
  pdftitle={§TITOLO§},pdfauthor={§AUTORE§},%
  pdfsubject={§SOTTOTITOLO§},pdfkeywords={}]{hyperref}

% ============================================================================
%  Fine del template
% ============================================================================
"""


def _argomento(testo: str) -> str:
    """Blindai un valore testuale per un argomento LaTeX."""
    testo = testo.replace("\\", r"\textbackslash{}")
    for car, sost in (("&", r"\&"), ("%", r"\%"), ("$", r"\$"), ("#", r"\#"),
                      ("_", r"\_"), ("{", r"\{"), ("}", r"\}"), ("~", r"\textasciitilde{}"),
                      ("^", r"\textasciicircum{}")):
        testo = testo.replace(car, sost)
    return testo


DESCRIZIONI_FORMATO = {
    "libro": "formato tascabile 15,24 x 22,86 cm, rilegatura fronte-retro",
    "a4": "A4 21 x 29,7 cm, stampa casalinga fronte-retro",
}


def render_template(meta: dict) -> str:
    """Restituisce il sorgente de `stile-libro.tex` per i metadati dati."""
    formato = str(meta.get("formato", "libro")).lower()
    stile = str(meta.get("stile", "classico")).lower()
    if formato not in FORMATI:
        raise ValueError("formato sconosciuto: %r (attesi: %s)" % (formato, ", ".join(FORMATI)))
    if stile not in STILI:
        raise ValueError("stile sconosciuto: %r (attesi: %s)" % (stile, ", ".join(STILI)))

    titolo = str(meta.get("titolo") or "Senza titolo").strip()
    sottotitolo = str(meta.get("sottotitolo") or "").strip()
    autore = str(meta.get("autore") or "Anonimo").strip()
    anno = str(meta.get("anno") or _dt.date.today().year).strip()
    editore = str(meta.get("editore") or "Edizione privata").strip()
    collana = str(meta.get("collana") or "").strip()
    copertina = str(meta.get("immagine_copertina") or "").strip()
    breve = str(meta.get("titolo_breve") or _titolo_breve(titolo)).strip()

    fmt = FORMATI[formato]
    tok = dict(STILI[stile])
    sostituzioni = {
        "OPZIONI_CLASSE": fmt["opzioni"],
        "GEOMETRIA": fmt["geometria"],
        "INTERLINEA": fmt["interlinea"],
        "FORMATO_NOME": formato,
        "FORMATO_DESC": DESCRIZIONI_FORMATO[formato],
        "STILE_NOME": stile,
        "DATA": _dt.date.today().isoformat(),
        "TITOLO": _argomento(titolo),
        "TITOLO_BREVE": _argomento(breve),
        "SOTTOTITOLO": _argomento(sottotitolo),
        "AUTORE": _argomento(autore),
        "ANNO": _argomento(anno),
        "EDITORE": _argomento(editore),
        "COLLANA": _argomento(collana),
        "IMMAGINE_COPERTINA": _argomento(copertina),
        "ACCENTO": tok.pop("accento"),
        "ACCENTO_CHIARO": tok.pop("accento_chiaro"),
        "FILETTO": tok.pop("filetto"),
        "INCHIOSTRO": tok.pop("inchiostro"),
        "TESTATINA": tok.pop("testatina"),
        "RIGA_TABELLA": tok.pop("riga_tabella"),
        "FONT_TITOLI": tok.pop("font_titoli"),
        "FONT_SEZIONI": tok.pop("font_sezioni"),
        "FILETTO_CAPITOLO": tok.pop("filetto_capitolo"),
        "RIGHELLO_SEZIONE": tok.pop("righello_sezione"),
        "RIQUADRO_OPZIONI": tok.pop("riquadro").replace("accento_chiaro", "accento_chiaro"),
        "COPERTINA_RIGA": tok.pop("copertina_riga"),
    }
    if tok:
        raise ValueError("token di stile non consumati: %s" % ", ".join(sorted(tok)))

    def _sostituisci(match: "re.Match[str]") -> str:
        nome = match.group(1)
        if nome not in sostituzioni:
            raise KeyError("token sconosciuto nel template: %s" % nome)
        return sostituzioni[nome]

    return re.sub(r"§([A-Z_]+)§", _sostituisci, CORPO)


def _titolo_breve(titolo: str) -> str:
    """Testatina delle pagine pari: il titolo senza il sottotitolo dopo i due punti."""
    return re.split(r"[:.—-]", titolo, maxsplit=1)[0].strip() or titolo


# --------------------------------------------------------------------------
# Documento dimostrativo: mostra a video ogni elemento del template.
# Serve a provare il template da solo, senza il libro.
# --------------------------------------------------------------------------

ESEMPIO = r"""% esempio.tex -- documento dimostrativo del template LaTeX
% Compilare con:  pdflatex esempio  (tre volte, per indice e riferimenti)
\input{§FILE_STILE§}
\begin{document}
\Frontespizio
\PaginaColophon{Questo \`e un documento dimostrativo: mostra come si scrive
ogni elemento del template. Sostituisci i testi di prova con i tuoi.}
\FrontMateria

\capitoloSenzaNumero{Avvertenze}
\paragrafoGuida{Le pagine che precedono il primo capitolo usano la numerazione
romana e non entrano nella numerazione dei capitoli. Si aprono con
\texttt{\textbackslash capitoloSenzaNumero}.}

\ApriCorpo

\chapter{Un capitolo di esempio}
\paragrafoCapolettera{Q}{uesto \`e il primo paragrafo di un capitolo: il
capolettera si ottiene con \texttt{\textbackslash paragrafoCapolettera\{Q\}\{uesto
\ldots\}}. Il resto del testo scorre normalmente, giustificato, con la sillabazione
italiana attiva.}

\paragrafoGuida{I paragrafi successivi rientrano di 1,2 em, come in un libro a
stampa.}

\section{Una sezione}
\paragrafoGuida{Le sezioni non sono numerate: la numerazione la porta il testo
del titolo, se serve. Sotto il titolo compare un filetto sottile.}

\begin{elenco}
  \item Un elenco puntato, con il simbolo nel colore d'accento.
  \item Voci annidate su quattro livelli.
  \begin{elenco}
    \item Secondo livello, con lineetta.
    \begin{elenco}
      \item Terzo livello.
    \end{elenco}
  \end{elenco}
\end{elenco}

\begin{elencoNumerato}
  \item Un elenco numerato.
  \item Con numeri nel colore d'accento.
\end{elencoNumerato}

\begin{citazione}{Herbert Shelton}
Non esistono cure per alcuna malattia perch\'e la malattia stessa \`e la cura.
\end{citazione}

\begin{citazione}{}
Una citazione senza attribuzione non mostra alcun trattino finale.
\end{citazione}

\begin{aforisma}{Ippocrate}
Madre Natura \`e l'unica vera medicina contro le malattie. Il medico deve solo
seguirne gli insegnamenti.
\end{aforisma}

\begin{riquadro}{Sintesi per il lettore}
Un riquadro per le sintesi e le note dell'autore. Se l'etichetta \`e vuota, la
barra del titolo non compare.
\end{riquadro}

\begin{tabellacontesto}{Due approcci a confronto}{X X}
\toprule
\rowcolor{rigatabella}\intestazione{Approccio riduzionista} & \intestazione{Approccio olistico}\\
\midrule
Focus sul sintomo isolato e sul patogeno esterno. & Focus sul terreno biologico e sulla suscettibilit\`a individuale.\\
Intervento chimico esogeno: farmaci e soppressione. & Rimozione delle cause di intossicazione e ripristino dell'omeostasi.\\
\bottomrule
\end{tabellacontesto}

\separatore

\avviso{Una nota breve e centrata, per le avvertenze dell'autore.}

\subsection{Un sottotitolo}
\paragrafoGuida{Testo con una nota a pi\`e di pagina.\footnote{Le note a pi\`e
finiscono in fondo alla pagina, con un filetto di separazione.}}

\subsubsection{Un sottotitolo di terzo livello}
\paragrafoGuida{Le figure si inseriscono in due modi: come galleggiante con
didascalia, oppure ferme nel punto in cui sono scritte.}
\begin{quote}\ttfamily\small
\textbackslash figura[didascalia]\{immagini/foto.jpg\}\{0.8\}\\
\textbackslash figurainline\{immagini/foto.jpg\}\{0.5\}
\end{quote}
\paragrafoGuida{La larghezza \`e una frazione della giustezza del testo.}

\chapter{Un secondo capitolo}
\paragrafoGuida{Le pagine dispari portano il titolo del capitolo nella
testatina, le pagine pari il titolo breve del libro.}

\end{document}
"""


def render_esempio(meta: dict, file_stile: str = "stile-libro") -> str:
    """Restituisce il sorgente del documento dimostrativo `esempio.tex`."""
    return ESEMPIO.replace("§FILE_STILE§", file_stile)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Genera un template LaTeX per un libro.")
    ap.add_argument("--out", default="stile-libro.tex")
    ap.add_argument("--titolo", default="Ritorno alla Vita")
    ap.add_argument("--sottotitolo", default="Saggio su alimentazione, salute e igienismo naturale")
    ap.add_argument("--autore", default="Gianluca Viti")
    ap.add_argument("--titolo-breve", default="")
    ap.add_argument("--anno", default=str(_dt.date.today().year))
    ap.add_argument("--editore", default="Edizione privata")
    ap.add_argument("--collana", default="")
    ap.add_argument("--formato", choices=sorted(FORMATI), default="libro")
    ap.add_argument("--stile", choices=sorted(STILI), default="classico")
    ap.add_argument("--immagine-copertina", default="")
    ap.add_argument("--meta-json", default="", help="file JSON con i metadati (sovrascrive le opzioni)")
    ap.add_argument("--esempio", action="store_true",
                    help="scrive anche esempio.tex, il documento dimostrativo del template")
    args = ap.parse_args(argv)

    meta = {
        "titolo": args.titolo, "sottotitolo": args.sottotitolo, "autore": args.autore,
        "titolo_breve": args.titolo_breve, "anno": args.anno, "editore": args.editore,
        "collana": args.collana, "formato": args.formato, "stile": args.stile,
        "immagine_copertina": args.immagine_copertina,
    }
    if args.meta_json and os.path.exists(args.meta_json):
        with open(args.meta_json, encoding="utf-8") as fh:
            meta.update(json.load(fh))

    testo = render_template(meta)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(testo)
    print("scritto %s (%d righe)" % (args.out, testo.count("\n") + 1))

    if args.esempio:
        cartella = os.path.dirname(os.path.abspath(args.out))
        nome_stile = os.path.splitext(os.path.basename(args.out))[0]
        percorso = os.path.join(cartella, "esempio.tex")
        with open(percorso, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_esempio(meta, nome_stile))
        print("scritto %s (documento dimostrativo)" % percorso)
    return 0


if __name__ == "__main__":
    sys.exit(main())
