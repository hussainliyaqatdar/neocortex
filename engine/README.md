# Ontology engine

NVIDIA [Auto Ontology](https://github.com/NVIDIA/auto-ontology) (Apache-2.0), run as a private service behind NeoCortex. It reads the warehouse, builds the ontology and hands it over as Apache Ossie documents.

## What runs where

| Part | Does |
|---|---|
| Engine (this folder) | Reads the warehouse. Builds terms, column meanings, relationships and metrics. Exports Apache Ossie. |
| NeoCortex | Sign-in, organizations, access rules, SQL execution, audit, analyst workflow, UI. Imports the Ossie documents. |

The engine never answers a user's question. NeoCortex writes and runs all SQL under its own access rules.

## Run it

Needs Git, Docker and `NVIDIA_API_KEY` in `neocortex-app/.env`.

```powershell
python setup.py
```

It fetches the pinned sources, loads the Wide World Importers sample into a local Postgres, and starts the engine. NeoCortex finds both through `neocortex.env`, written by the script. Restart NeoCortex afterwards.

| Command | Does |
|---|---|
| `python setup.py load` | Reloads the sample warehouse from scratch |
| `python setup.py stop` | Stops the containers and keeps the data |

## One change to upstream code

`patch_converter.py` fixes Apache Ossie's NVIDIA converter, which refused to export a model where the engine had described one table as two concepts.

## Limits

- Only ports 5434 (Postgres) and 3001 (engine) are published, on this machine only. The engine trusts the caller, so never expose it.
- The engine has no concept of organizations. In this trial it serves the sample warehouse only.
- NVIDIA's free key is for evaluation. Do not point the engine at confidential or personal data.
- The deployed Render service does not run the engine.
