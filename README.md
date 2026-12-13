# Plan better, research better

![Bits x la Marató](img/logo-bitsxlamarato_50efib.png)

Repte de l'Hospital de Sant Pau per a Bits x la Marató 2026.

L'objectiu és muntar el calendari d'un assaig clínic (NEURO-RUTA 02): cada
participant ha de fer totes les visites i proves del protocol (analítiques, RM,
PET...) dins d'unes finestres de temps, compartint consultoris, equips i
professionals amb la resta. Aquí ho resolem amb un planificador (OR-Tools CP-SAT)
i un petit panell web per veure i provar el resultat.

![Protocol NEURO-RUTA 02: fases, finestres i activitats](img/protocol.png)

Aquesta és la foto del protocol: cada fase té la seva finestra (respecte el dia
basal D0) i la llista d'activitats que s'hi fan. És el punt de partida de tot.

## Com funciona, de dalt a baix

1. **Llegir l'Excel.** L'arxiu de l'assaig (`data/raw/`) es converteix en un
   objecte `Estudi` i es desa a `data/processed/estudi.json`. Aquest fitxer és la
   font de veritat: hi ha els pacients, el protocol, els consultoris i els
   bloquejos.
2. **Calcular les franges vàlides.** Per a cada pacient, fase i activitat mirem
   quins dies i hores són realment possibles, creuant la seva disponibilitat amb
   la dels recursos i restant tancaments, bloquejos i cites d'altres protocols.
3. **Planificar.** El model de CP-SAT tria una franja per a cada activitat
   respectant les regles del protocol (ordre de visites, informes que arriben a
   D+k, temps de trasllat, límit de minuts al dia...). Té dos modes de resolució:
   seqüencial i global.
4. **Mirar-ho.** Els resultats es guarden a `outputs/` i els mostra el panell de
   Streamlit (`src/app.py`), que també permet provar l'admissió d'un pacient nou
   sobre un calendari ja en marxa.

## El planificador

- **Mode seqüencial**: col·loca els pacients un a un (començant pels més
  difícils) i després fa una passada d'optimització global. És ràpid i estable.
- **Mode global**: intenta encabir tots els pacients alhora. Troba solucions, però
  necessita més temps.

![Comparativa dels dos models al panell](<img/dos models.png>)

La comparativa ensenya, per a cada model, si hi ha solució, el temps de càlcul,
les cites, els dies presencials i un petit heatmap de visites per dia. També es
pot veure el detall per pacient.

A més, cada pacient té un **perfil de preferències** (treballador, jubilat o
equilibrat) que canvia els pesos de la funció objectiu: un treballador prioritza
compactar dies; un jubilat, evitar desplaçaments i tenir pauses. Els perfils es
poden definir a `config/perfils.yaml`.

## El panell web

Amb `python -m streamlit run src/app.py` s'obre un panell que llegeix l'`Estudi` i els
resultats de `outputs/`. Des d'allà es pot:

- veure el catàleg d'activitats i les regles del protocol;
- revisar la taula de pacients;
- executar els dos models i comparar-los;
- explorar el calendari d'un pacient fase a fase;
- simular l'entrada d'un pacient nou;
- comparar els 3 perfils per a un mateix pacient;
- descarregar el calendari d'un pacient en `.ics` o el full de cites en `.csv`.

![Explorador del calendari per pacient i fase](<img/execucio model.png>)

L'explorador mostra l'agenda horària d'una fase concreta: franges disponibles del
pacient, dies bloquejats, cites assignades i el marge de neteja de cada visita.
Les mètriques de dalt canvien segons la fase que triïs.

![Full de cites, comparativa de perfils i entregables](<img/caracteritzacio pacient.png>)

Per a cada pacient també es pot comparar com canviaria la seva agenda segons el
perfil (treballador / equilibrat / jubilat) i descarregar els entregables.

## Estructura

```
config/
  perfils.yaml       Perfils de pacient i escales de la funció objectiu
  model.yaml         Config general del model (ordre de fases, hora d'informe...)
data/
  raw/               Excel d'entrada + informes.yaml + restriccions.yaml
  processed/
    estudi.json      Font de veritat del planificador
outputs/             Resultats desats (sequential/global) i imatges generades
notebooks/           Exploració, gràfics i calendari de l'estudi
plots/               Gràfics exportats pels notebooks
src/                 Models, generació de dades, franges, planificador i panell
```

## Posar-se en marxa

Cal [uv](https://docs.astral.sh/uv/) i Python 3.14. Per instal·lar dependències:

```bash
uv sync
```

Si vols activar l'entorn a mà:

```bash
source .venv/bin/activate
```

Genera l'`estudi.json` a partir de l'Excel de `data/raw/`:

```bash
uv run python -m src.generar_dades
```

Executa el planificador:

```bash
uv run python -m src.scheduler --perfil equilibrat --ordre facil_primer --resum
```

O obre el panell web:

```bash
uv run python -m streamlit run src/app.py
```

> **Windows:** si el sistema et bloqueja `streamlit.exe` (per una directiva de
> control d'aplicacions, Smart App Control o AppLocker), executa'l com a mòdul
> (`python -m streamlit`) tal com es mostra a dalt. Així s'evita el llançador
> `.exe` de la virtualenv, que és el que sol quedar bloquejat.

## Comandes del planificador

Totes parteixen de l'`Estudi` (`--estudi`, per defecte `data/processed/estudi.json`):

```bash
# Tots els pacients, amb resum
uv run python -m src.scheduler --perfil equilibrat --ordre facil_primer --resum

# Un subconjunt de pacients amb l'agenda completa
uv run python -m src.scheduler -p P001 P002 --perfil treballador

# Perfils individuals
uv run python -m src.scheduler --perfils P001:treballador P002:jubilat

# Resolució global simultània
uv run python -m src.scheduler --mode global

# Exportar les cites planificades
uv run python -m src.scheduler --exportar data/processed/solucio.json
```

Opcions: `-p/--pacients`, `--perfil`, `--perfils`, `--ordre`
(`facil_primer` | `dificil_primer` | `id`), `--mode` (`sequential` | `global`),
`-t/--temps`, `--resum`, `--exportar`, `--estudi`, `--protocol`. Ajuda completa
amb `uv run python -m src.scheduler --help`.

## Altres comandes

```bash
# Generar l'Estudi (equivalent: uv run neuro-ruta-02)
uv run python -m src.generar_dades

# Comptar les franges vàlides de l'Estudi
uv run python -m src.preparar_franges

# Planificar tots els protocols de l'Estudi
uv run python -m src.executar_proves

# Notebooks
uv run jupyter lab notebooks/
```

## Notebooks

- `consulta_dades.ipynb` — carrega `estudi.json` i l'ensenya en taules.
- `finestres_valides.ipynb` — calcula les franges vàlides i dibuixa la
  disponibilitat per participant i activitat (gràfics a `plots/`).
- `calendari_estudi.ipynb` — planifica un cop, desa l'`Estudi` planificat i en
  treu gràfics i el calendari HTML.

## Autors

- Danae Canillas
- Xavier Rubies ([@XavierRubiesCullell](https://github.com/XavierRubiesCullell))
