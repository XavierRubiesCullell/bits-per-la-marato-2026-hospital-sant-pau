# bits-per-la-marato-2026-hospital-sant-pau
Repositor per al repte "Plan better research better" de l'Hospital de Sant Pau a Bits x la Marató 2026.

## Estructura del projecte

```
.
├── data/
│   ├── raw/            # Dades d'entrada (Excel: NEURO_RUTA_02_calendaris_i_dades_2027.xlsm)
│   └── processed/      # JSONs generats a partir de les dades d'entrada
├── notebooks/
│   ├── consulta_dades.ipynb      # Exploració dels objectes generats
│   └── finestres_valides.ipynb   # Finestres i forats vàlids (genera gràfics)
├── plots/              # Gràfics PNG generats pel notebook de finestres
├── scheduler.py        # Planificador (punt d'entrada)
├── src/
│   ├── __init__.py
│   ├── models.py            # Dataclasses del domini
│   ├── generar_dades.py     # Generació dels JSONs
│   ├── preparar_forats.py   # Càlcul de finestres/forats vàlids
│   └── scheduler.py         # Planificador amb OR-Tools
├── pyproject.toml
└── uv.lock
```

## Requisits

- [uv](https://docs.astral.sh/uv/) (gestor d'entorn i dependències)
- Python 3.14 (fixat a `.python-version`)

## Activar l'entorn

L'entorn virtual es gestiona amb `uv`. Per crear-lo i instal·lar les dependències:

```bash
uv sync
```

Per activar l'entorn virtual de forma manual:

```bash
source .venv/bin/activate      # macOS / Linux (zsh/bash)
# .venv\Scripts\activate       # Windows (PowerShell)
```

Alternativament, pots executar qualsevol comanda dins l'entorn sense activar-lo, amb `uv run`:

```bash
uv run python -m src.generar_dades
```

## Generar els JSONs

Assegura't que el fitxer Excel d'entrada és a `data/raw/` i executa:

```bash
uv run python -m src.generar_dades
```

Els JSONs es desaran a `data/processed/`:

- `pacients.json`
- `consultoris.json`
- `protocols.json`
- `fases.json`
- `activitats.json`
- `activitats_per_fase.json`
- `cites.json`
- `bloquejos.json`

## Notebook d'exploració

Amb l'entorn activat, obre el notebook:

```bash
uv run jupyter lab notebooks/consulta_dades.ipynb
```

El notebook afegeix automàticament `src/` al `sys.path` i llegeix els JSONs de `../data/processed/`.

## Generar els gràfics

El notebook `notebooks/finestres_valides.ipynb` calcula les finestres vàlides i desa els gràfics a `plots/`:

```bash
uv run jupyter lab notebooks/finestres_valides.ipynb
```

Els fitxers PNG es guarden a `plots/` (`01_mapa_calor_disponibilitat.png`, `02_linia_temporal_P001.png`, `03_competencia_pet01.png`, `04_linia_temporal_tots_pacients.png`, `05_dies_disponibles_per_activitat.png`).

## Executar el planificador

Un cop generats els JSONs a `data/processed/`, executa el planificador:

```bash
uv run python scheduler.py
```
