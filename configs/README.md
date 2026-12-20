# SuperNav Configurations

**English** | [简体中文](README.zh-CN.md)

Recipes in `experiments/` are example templates. Before running an experiment,
prepare:

1. Scene assets or datasets and a compatible simulator environment.
2. A configuration adapted to your machine: model, credentials, paths, and services.
3. Task instructions or a manifest with the matching scenes, spawn poses, and goals.

Provide GT when required by the selected scoring procedure. Discover templates
with `supernav config list`. Fill all required fields in one complete JSON file.
Run with `supernav run --config /path/to/experiment.json`.
For a single episode, use `supernav run-one --config /path/to/experiment.json`
with exactly one task and arm in `selection`.
`benchmarks/` provides general prompt templates.

| Example recipe | Purpose |
| --- | --- |
| `habitat-geo-based-executor` | Habitat navigation with a geometry-based executor and native Skills |
| `habitat-learned-executor` | Habitat navigation with a learned local policy and native Skills; requires a policy service |
| `ai2thor-primitive` | AI2-THOR demand-driven navigation with primitive actions |

The supplied file owns model.name, reasoning effort, provider, authentication
reference, timeout, tool whitelist, skills, image history, scene dataset,
hardware and selection. Task manifests contain scene IDs, poses, prompts and
goals. Remove scene_dataset_config_file from legacy task rows.
Incomplete fields, duplicate keys and inheritance are rejected. Credentials are
referenced by auth_file or provider.env_key.
