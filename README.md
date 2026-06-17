# SpriteGraph

SpriteGraph is a portable image/sprite index for agents. It scans Unity projects
or ordinary asset folders, records compact visual metadata, and lets agents find
useful sprites without repeatedly walking large folders.

It does not require the Unity Editor. It reads image files, `.meta` files,
Addressables group assets, and text references from prefabs/scenes/assets.

## Requirements

```powershell
python -m pip install pillow
```

## Build An Index

From a project root:

```powershell
python agent-kit/tools/spritegraph/spritegraph.py build `
  --root . `
  --include UnityProject/YourGame/Assets `
  --refs UnityProject/YourGame/Assets `
  --index .spritegraph/spritegraph.json
```

For a non-Unity project, point `--include` at any image folder and omit `--refs`.

## Query

```powershell
python agent-kit/tools/spritegraph/spritegraph.py query button --tag green --limit 10
python agent-kit/tools/spritegraph/spritegraph.py query collection background --limit 10
python agent-kit/tools/spritegraph/spritegraph.py query --color "#FFD24A" --size 296x124
python agent-kit/tools/spritegraph/spritegraph.py query npc --referenced
python agent-kit/tools/spritegraph/spritegraph.py query --unreferenced --tag icon
```

`--index` can be passed either before the subcommand or inside it:

```powershell
python agent-kit/tools/spritegraph/spritegraph.py --index .spritegraph/spritegraph.json query button
python agent-kit/tools/spritegraph/spritegraph.py query button --index .spritegraph/spritegraph.json
```

## Incremental Update

After adding, deleting, moving, or changing images, update the existing index:

```powershell
python agent-kit/tools/spritegraph/spritegraph.py update
```

`update` reuses unchanged image entries, re-analyzes new or modified images,
removes deleted images, refreshes Addressable addresses, and rebuilds detected
references. By default it uses the `root`, `include`, and `refs` stored in the
existing index.

You can override the scan scope:

```powershell
python agent-kit/tools/spritegraph/spritegraph.py update `
  --include UnityProject/YourGame/Assets/ResAddressable/FolderMode/Sprites `
  --refs UnityProject/YourGame/Assets
```

## Find Similar Images

```powershell
python agent-kit/tools/spritegraph/spritegraph.py similar Assets/Design/reference.png --limit 12
```

Similarity in this first version is lightweight: perceptual hash, color
histogram, aspect ratio, and average color. It is fast and dependency-light.
Future versions can add CLIP/embedding vectors without changing the JSON index
shape for existing fields.

## OCR And CLIP Extensions

These are not enabled in the lightweight default build yet, but they are natural
next steps:

- OCR reads text inside images, such as title ribbons, buttons, watermark text,
  and UI screenshots. It helps answer queries like "find the button art that has
  OK text" or "which imported mockup contains Collection".
- CLIP embeddings convert images and text into vectors in the same semantic
  space. They help answer fuzzy queries like "luxury golden reward icon",
  "angry NPC portrait", or "image most similar to this reference screenshot",
  even when the filename has no useful words.

OCR helps with text-bearing art. CLIP helps with semantic visual search. Both are
more expensive than the current Pillow-only metadata pass, so keep them optional.

## Output

The index defaults to:

```text
.spritegraph/spritegraph.json
```

Each entry includes:

- path, name, extension
- Unity guid from `.meta`
- Addressable addresses when detectable
- width, height, aspect ratio
- alpha ratio
- average color and dominant colors
- inferred tags such as `button`, `icon`, `green`, `sliced`
- sprite import hints such as border/sliced data
- detected text references from prefabs/scenes/assets
- compact histogram and perceptual hash for similarity search

## Suggested Agent Workflow

Before opening many images, run:

```powershell
python agent-kit/tools/spritegraph/spritegraph.py query "<intent>" --limit 10
```

Only inspect the top candidates. Run `update` after normal art changes, and run
`build` again when you want a completely clean index.
