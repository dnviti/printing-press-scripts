# Da un documento ODT a un libro LaTeX

Due script trasformano un libro scritto con LibreOffice in un libro impaginato
con LaTeX. Uno genera il template, l'altro lo riempie con il contenuto.

| script | cosa produce |
| --- | --- |
| `latex_book_style.py` | `stile-libro.tex`, il preambolo completo di un libro |
| `odt_to_latex.py` | la conversione di un `.odt`, più immagini e file di compilazione |

## Requisiti

Python 3.11 con Pillow per la conversione. Una distribuzione TeX con
`pdflatex` per la compilazione. Su TeX Live e MiKTeX mancano solo alcune
estensioni, che entrambi installano da soli alla prima compilazione:

```
babel-italian tex-gyre microtype geometry graphics xcolor booktabs colortbl
enumitem titlesec tocloft fancyhdr caption needspace morefloats etoolbox
tcolorbox tikzfill pdfcol csquotes setspace lettrine newunicodechar hyperref
```

## Uso

Genera il template da solo, per vedere come è fatto:

```
python latex_book_style.py --out stile-libro.tex --esempio
pdflatex esempio
```

`--esempio` scrive anche `esempio.tex`, un documento che mostra ogni elemento
del template. Compila senza il libro.

Converti un libro:

```
python odt_to_latex.py "Libri/Ritorno alla vita.odt" ^
    --out "Libri/RitornoAllaVita-latex" ^
    --titolo "Ritorno alla Vita" ^
    --sottotitolo "Saggio su alimentazione, salute e igienismo naturale" ^
    --autore "Gianluca Viti" ^
    --report
```

Poi compila, tre volte, perché indice e riferimenti si assestino:

```
cd "Libri/RitornoAllaVita-latex"
compila.bat
```

`--report` stampa il conteggio dei blocchi riconosciuti, la mappatura delle
immagini, gli avvisi e un controllo di bilanciamento degli ambienti LaTeX.
Leggilo prima di compilare. Se qualcosa è finito nel tipo sbagliato, lo vedi
lì e non dopo tre minuti di `pdflatex`.

## Opzioni che contano

`--formato libro` impagina in 15,24 x 22,86 cm, con rilegatura fronte-retro e
margine interno più largo. È il formato di un saggio a stampa.

`--formato a4` impagina in A4 su una sola facciata logica, con margini uguali.
Serve per stampare in casa senza pinzatrice.

`--stile classico` usa Palatino per il testo e filetti sottili verde bosco.

`--stile moderno` usa titoli senza grazie, riquadri pieni e verde acqua.

`--solo-template` scrive soltanto `stile-libro.tex`, senza convertire il libro.
Serve a riusare il template su un altro testo.

`--dpi-immagini 300` ridimensiona le fotografie alla risoluzione che serve
alla larghezza di stampa. Alzarlo gonfia il PDF senza guadagno visibile.

## Cosa viene riconosciuto da solo

Il convertitore legge `content.xml` e `styles.xml` e risolve l'ereditarietà
degli stili prima di decidere qualsiasi cosa. Non si fida dei nomi degli stili,
che in un documento passato per LibreOffice sono centinaia e non significano
nulla.

Riconosce i capitoli dal testo `Capitolo N`, ricava il titolo dal paragrafo
successivo, e ricostruisce la gerarchia di sezioni e sottosezioni dal livello
di struttura e dalle proprietà del carattere. Le tabelle di confronto
diventano tabelle con intestazione colorata e didascalia numerata. Le
fotografie diventano figure con la didascalia in maiuscolo che le accompagna
nel documento. Gli elenchi puntati e numerati arrivano fino a quattro livelli
di annidamento. Le citazioni fra caporali o virgolette diventano blocchi
rientrati con l'attribuzione a destra. I paragrafi che cominciano con
`Sintesi per il lettore:` diventano riquadri.

L'indice lo genera LaTeX dal contenuto reale, quindi non si sfasa mai. Il
documento di partenza aveva un indice scritto a mano, che viene scartato.

## Struttura dell'output

```
Libri/RitornoAllaVita-latex/
  RitornoAllaVita.tex     file principale, richiama gli altri due
  stile-libro.tex         il template, rigenerabile con latex_book_style.py
  frontmateria.tex        avvertenze, prefazione, introduzione
  contenuto.tex           i 49 capitoli
  immagini/               le fotografie, ridimensionate
  metadata.json           titolo, autore, conteggi, mappatura immagini
  compila.bat             tre passate di pdflatex
```

`RitornoAllaVita.tex` è l'unico file da compilare. Gli altri tre si
richiamano da soli.

## Riusare il template su un altro libro

```
python latex_book_style.py --out stile-libro.tex ^
    --titolo "Il mio libro" --autore "Nome Cognome" --formato a4 --stile moderno
```

Poi scrivi un file principale come `RitornoAllaVita.tex` e riempi il corpo con
le macro del template. Le principali sono `\chapter{}`, `\section{}`,
`\paragrafoGuida{}`, `\paragrafoCapolettera{}{}`, `\begin{elenco}`,
`\begin{elencoNumerato}`, `\begin{citazione}{fonte}`, `\begin{aforisma}{fonte}`,
`\begin{riquadro}{etichetta}`, `\begin{tabellacontesto}{didascalia}{X X}`,
`\figura[didascalia]{file}{frazione}`, `\separatore`, `\avviso{}`.

## Limiti noti

Il convertitore è tarato sul libro `Ritorno alla vita` e sulle convenzioni di
quella redazione. Su un altro documento le euristiche possono sbagliare
qualche titolo o qualche didascalia. `--report` serve a questo: mostrare
subito dove ha sbagliato.

Il libro non ha note a piè di pagina, collegamenti ipertestuali né un indice
analitico, quindi il template non li esercita. Le macro per le note
funzionano, perché sono quelle di LaTeX.
