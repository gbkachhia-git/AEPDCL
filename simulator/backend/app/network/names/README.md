# Organisation-unit names (editable)

`msedcl_pune.json` holds the **placeholder** names of the simulated utility's organisation units (MSEDCL-style hierarchy
DISCOM > Region > Zone > Circle > Division > Sub-division > Substation). They are **not** MSEDCL's official unit names and the
network is synthetic.

## How names are applied
* Lists are applied **by index** in generation order: `regions[0]` = `R1`, `zones[0]` = `Z1`, `circles[0]` = `Z1-C1`, `circles[1]` = `Z1-C2`, ...
  (circles/divisions/sub-divisions are numbered globally across the network in the order they are generated), `substations[0]` = `SS01`.
  Unit IDs never depend on names; renaming never changes an ID.
* A list shorter than the unit count: the rest get generic names (`Zone 3`, `Circle 5`, `Sub-division 9`; substations `Locality 11`).
  Extra entries are ignored.
* Substation asset names are `"{SSnn} {name} 33/11 kV S/S (synthetic)"`.
* `level_labels` are the display labels the portal uses ("Sub-division" ...); `_note` and any key starting with `_` are ignored.
* Names are copied into the database when the network is (re)generated (`POST /network/generate`, portal "Regenerate network", `python -m app.cli generate`);
  editing the file does not rename an existing network.

## Schema
```json
{"_note": "...", "discom": "...", "regions": [], "zones": [], "circles": [], "divisions": [], "subdivisions": [], "substations": [],
 "level_labels": {"region": "Region", "zone": "Zone", "circle": "Circle", "division": "Division", "subdivision": "Sub-division", "substation": "Substation"}}
```
All keys are optional; every name must be a non-empty string of at most 80 characters.

## Using your own file
Copy `msedcl_pune.json`, edit it and set `SIM_NAMES_FILE` to its **absolute** path (UTF-8 JSON). In Docker, mount it read-only into the container and set the variable
(`volumes: ["./my_names.json:/srv/sim/names/my_names.json:ro"]`, `SIM_NAMES_FILE=/srv/sim/names/my_names.json`).
If the file is missing or invalid the simulator logs a warning naming the problem (e.g. `'circles[1]' must be a non-empty string`) and uses the shipped default.
