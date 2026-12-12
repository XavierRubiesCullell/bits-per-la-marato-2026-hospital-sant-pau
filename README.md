# Plan better, research better

![Bits x la Marató](img/logo-bitsxlamarato_50efib.png)

Repte de l'Hospital de Sant Pau per a Bits x la Marató 2026.

L'objectiu és programar el calendari d'un assaig clínic (NEURO-RUTA 02) tenint en
compte totes les restriccions: cada participant ha de passar per totes les
visites i proves del protocol (analítiques, visites, RM, PET...) dins d'unes
finestres de temps, i ho ha de fer compartint uns recursos limitats (consultoris,
equips i professionals) amb la resta de participants. Coordinar-ho tot és
complicat, per això ho resolem amb un planificador.

## Com funciona

1. **Llegir les dades.** L'Excel de l'assaig (`data/raw/`) es converteix en un
   objecte `Estudi`, que es desa a `data/processed/estudi.json`.
2. **Calcular les franges horàries vàlides.** A partir de l'`Estudi`, per a cada
   participant, fase i activitat mirem quins dies i hores reals són possibles,
   creuant la seva disponibilitat amb la dels recursos i restant tancaments,
   bloquejos i cites d'altres protocols.
3. **Planificar.** Un model de programació per restriccions (OR-Tools CP-SAT)
   tria una franja horària per a cada activitat complint les regles del protocol
   (ordres, retards d'informes, temps de trasllat, límit de minuts al dia...).
4. **Explorar.** Els notebooks i els gràfics ens deixen veure on hi ha colls
   d'ampolla (sobretot el PET) abans de confiar en el calendari.

## Estructura

```
config/
  perfils.yaml      Perfils de pacient i escales de la funció objectiu
  model.yaml        Config general del model (ordre de fases, hora d'informe, grups de sala)
data/
  raw/              Excel d'entrada i informes.yaml
  processed/
    estudi.json     Font de veritat del planificador
notebooks/          Exploració i gràfics
plots/              Gràfics exportats
src/                Models, generació de dades, franges horàries i planificador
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

Genera `estudi.json` a partir de l'Excel de `data/raw/`:

```bash
uv run python -m src.generar_dades
```

Executa el planificador sobre `data/processed/estudi.json`:

```bash
uv run python -m src.scheduler --perfil equilibrat --ordre facil_primer --resum
```

El planificador llegeix l'`Estudi`, planifica els pacients del protocol indicat
i retorna les cites generades.

## Comandes del planificador

Totes parteixen de l'`Estudi` (`--estudi`, per defecte `data/processed/estudi.json`):

```bash
# Tots els pacients del protocol (primer per defecte), resum de KPIs
uv run python -m src.scheduler --perfil equilibrat --ordre facil_primer --resum

# Només un subconjunt de pacients i agenda completa
uv run python -m src.scheduler -p P001 P002 --perfil treballador

# Perfils individuals per pacient
uv run python -m src.scheduler --perfils P001:treballador P002:jubilat

# Resolució global simultània (tots alhora) en lloc de sequential
uv run python -m src.scheduler --mode global

# Ordre d'inserció alternatiu
uv run python -m src.scheduler --ordre dificil_primer

# Exportar les cites planificades a JSON
uv run python -m src.scheduler --exportar data/processed/solucio.json

# Un altre protocol de l'Estudi
uv run python -m src.scheduler --protocol NEURO-RUTA-02
```

Opcions: `-p/--pacients`, `--perfil`, `--perfils`, `--ordre`
(`facil_primer` | `dificil_primer` | `id`), `--mode` (`sequential` | `global`),
`-t/--temps`, `--resum`, `--exportar`, `--estudi`, `--protocol`.

## Perfils de pacient

El perfil SOFT és **per pacient**: cada `Pacient` de l'`Estudi` en porta un. Es
poden definir a `config/perfils.yaml`:

```yaml
perfil_defecte: equilibrat   # per defecte, tots equilibrats
perfils_pacients:
  P001: treballador
  P002: jubilat
```

En generar l'`Estudi` (`generar_dades`), cada pacient rep el seu perfil (o el
`perfil_defecte` si no se n'especifica cap). El planificador, per defecte, fa
servir el perfil propi de cada pacient. Es pot sobreescriure puntualment:

- `--perfil <perfil>` → força un perfil global per a tots els pacients.
- `--perfils P001:treballador P002:jubilat` → override per a pacients concrets
  (té prioritat sobre tot).

Ordre de prioritat: `--perfils` > `--perfil` > perfil del pacient (`Estudi`) > `perfil_defecte`.

Ajuda completa:

```bash
uv run python -m src.scheduler --help
```

## Altres comandes

```bash
# Generar l'Estudi des de l'Excel de data/raw/ (equivalent: uv run neuro-ruta-02)
uv run python -m src.generar_dades

# Calcular i comptar les franges horàries vàlides de l'Estudi
uv run python -m src.preparar_franges

# Executar el planificador sobre tots els protocols de l'Estudi
uv run python -m src.executar_proves

# Notebooks d'exploració i gràfics
uv run jupyter lab notebooks/
```

## Què hi ha als notebooks

- `consulta_dades.ipynb` — carrega `estudi.json` i l'ensenya en taules.
- `finestres_valides.ipynb` — calcula les franges horàries vàlides a partir de l'`Estudi` i
  dibuixa la disponibilitat per participant i activitat. Els gràfics es desen a
  `plots/` i cada un va acompanyat d'una conclusió breu.

## Estat

El planificador llegeix l'`Estudi`, planifica tots els pacients del protocol
amb CP-SAT i retorna les cites. El calendari resultant es pot desar tornant a
serialitzar l'`Estudi`.

## Autors

- Danae Canillas ([@danae.canillas](https://github.com/))
- Xavier Rubies ([@XavierRubiesCullell](https://github.com/XavierRubiesCullell))
