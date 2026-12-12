# Plan better, research better

![Bits x la Marató](img/logo-bitsxlamarato_50efib.png)

![Bits amb La Marató](img/images.jpeg)

Repte de l'Hospital de Sant Pau per a Bits x la Marató 2026.

L'objectiu és programar el calendari d'un assaig clínic (NEURO-RUTA 02) tenint en
compte totes les restriccions: cada participant ha de passar per totes les
visites i proves del protocol (analítiques, visites, RM, PET...) dins d'unes
finestres de temps, i ho ha de fer compartint uns recursos limitats (consultoris,
equips i professionals) amb la resta de participants. Coordinar-ho tot és
complicat, per això ho resolem amb un planificador.

## Com funciona, en quatre passes

1. **Llegir les dades.** L'Excel de l'assaig (`data/raw/`) es converteix a JSONs
   a `data/processed/` per treballar-hi còmodament.
2. **Calcular els forats vàlids.** Per a cada participant, fase i activitat
   mirem quins dies i hores reals són possibles, creuant la seva disponibilitat
   amb la dels recursos i restant tancaments i estones ocupades.
3. **Planificar.** Un model de programació per restriccions (OR-Tools CP-SAT)
   tria un forat per a cada activitat complint les regles del protocol
   (ordres, retards d'informes, temps de trasllat, límit de minuts al dia...).
4. **Explorar.** Els notebooks i els gràfics ens deixen veure on hi ha colls
   d'ampolla (sobretot el PET) abans de confiar en el calendari.

## Estructura

```
data/
  raw/          Excel d'entrada
  processed/    JSONs generats
notebooks/      Exploració i gràfics
plots/          Gràfics exportats
src/            Models, generació de dades, forats i planificador
scheduler.py    Punt d'entrada del planificador
```

## Posar-se en marxa

Cal [uv](https://docs.astral.sh/uv/) (Python 3.14). Per instal·lar dependències:

```bash
uv sync
```

O, si vols activar l'entorn a mà:

```bash
source .venv/bin/activate
```

Genera els JSONs a partir de l'Excel de `data/raw/`:

```bash
uv run python -m src.generar_dades
```

Executa el planificador (per defecte planifica el participant `P001`):

```bash
uv run python scheduler.py
```

I si vols mirar les dades i els gràfics:

```bash
uv run jupyter lab notebooks/
```

## Què hi ha als notebooks

- `consulta_dades.ipynb` — carrega els JSONs i els ensenya en taules.
- `finestres_valides.ipynb` — calcula els forats vàlids i dibuixa la
  disponibilitat per participant i activitat. Els gràfics es desen a `plots/` i
  cada un va acompanyat d'una conclusió breu.

## Estat

El planificador resol un participant alhora i busca una solució factible (encara
sense optimitzar). El següent pas natural és planificar tots els participants
junts perquè competeixin pels mateixos recursos.

## Autors

- Danae Canillas ([@danae.canillas](https://github.com/))
- Xavier Rubies ([@XavierRubiesCullell](https://github.com/XavierRubiesCullell))
