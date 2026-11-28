<p align="center"><img src="docs/banner.jpg" alt="MHUR Skin Swapper" width="100%"></p>

# <img src="assets/icon.png" width="40" align="top"> MHUR Skin Swapper

A desktop tool for **My Hero Ultra Rumble** that moves skin mods (`.pak`) onto a different character or skin.

1. **Mod**: open (or drag in) a mod `.pak`. The app works out which character and skin it replaces.
2. **Character**: pick any character from the season list. Every character has a face icon and a name.
3. **Skin**: pick the target skin from its thumbnails. Colour variants share one model, so they all get the change.
4. **Swap**: choose a mode and click **Build**. You get a new `.pak` back.

![Outfit transfer preview: mod (Toga) | target (Shinso Shinobi) | result](docs/outfit_preview.png)

## Modes

| Mode | What you get | Needs | Status |
|---|---|---|---|
| **Outfit transfer** (default) | The mod's clothes on the **target character's own body, face and hair**. Example: Lady Nagant's Akaashi outfit put on Shinso's Shinobi skin gives Shinso wearing that outfit. | MhurExport (bundled), Blender 4.x, Unreal Engine 4.27 (to cook) | Experimental |
| **Slot swap** | The whole modded model moved to another skin slot, so the mod's character comes along with it. | Nothing extra | Tested: output is byte-identical to a mod author's own swap |

### How outfit transfer works
1. The modded mesh, the original skin it replaced and the target skin are exported from the paks to glTF (CUE4Parse).
2. The app compares the mod with the original skin and finds the parts that are new or reshaped clothing (head, face and hair are left out by default).
3. Those parts are moved onto the target's bind pose bone by bone. All MHUR characters share one skeleton (`SK_Ch000_Default_00_Skeleton`). The cloth is then pushed out of the target's body by the "push-out" margin.
4. The pieces are merged with the parts of the target skin you keep. The target's old clothes are hidden (you choose which, using the tick boxes).
5. Blender turns the result into an FBX. Unreal 4.27 imports it against placeholder assets at the game's paths (skeleton, materials, physics, post-process AnimBP) and cooks it.
6. The mod's materials and textures move to `…/<target skin>/Outfit/` and every reference is rewritten. Everything is then packed as `z_<mod>_outfit_on_ChXXX_<skin>-WindowsNoEditor_P.pak`.

If UE 4.27 isn't set up, the app stops before the cook. It leaves a `<name>_manual/` folder with the FBX, `ue_job.json` and the already-relocated materials pak, so you can cook it later.

Click **Preview** before building to see a render of mod | target | result.

## Install
- **Windows build**: download `MHURSkinSwapper-win64.zip` from Releases (or from the Actions artifact), unzip it and run `MHURSkinSwapper.exe`.
- **From source**: install Python 3.10+, then run `pip install -r requirements.txt` and `python run_app.py`.
  For the exporter, run `dotnet build -c Release` in `exporter/` (.NET 10 SDK).
- Open **Settings** to set:
  - **Blender** (`blender.exe`, 4.x)
  - **UE 4.27** (`UE4Editor-Cmd.exe`, free from the Epic Games Launcher)
  - The game's **Paks folder** (`…\My Hero Ultra Rumble\HerovsGame\Content\Paks`)
  - The game's **AES key**, if needed

  Having the game paks set lets the app use the exact original meshes and material paths. Without them it falls back to the public ultrarumble.com viewer models.

## Using the result
- The finished `.pak` is always saved to your **Downloads** folder. If your game's Paks folder is set in Settings, a copy is also put straight into `…\HerovsGame\Content\Paks\~Mods\` (created if missing), so you can just start the game. Untick "Also put it straight into my game's ~Mods folder" on the Swap page to turn that off. The name always ends in `_P.pak`.
- Mods need the Steam launch option `-fileopenlog`.
- Remove the original mod if both target the same slot.

## New season
Skin lists change every season, so the app keeps one season file per season (`data/seasons/<name>/season.json`). You can switch between them in the toolbar.
- **Update season (online)**: downloads the current character and skin list, names, face icons and thumbnails from ultrarumble.com.
- **Add new skins from game files**: scans your installed game paks (needs the AES key) and adds any skin meshes the website doesn't list yet.

## Notes
- Hair and cloth physics use the target skin's physics asset. Unusually long mod cloth may clip until you raise the push-out margin, or untick it.
- Mods are client-side cosmetics, but modifying game files is against most games' terms. Use them at your own risk, and don't use them online if that worries you.

## Credits
[CUE4Parse](https://github.com/FabianFG/CUE4Parse) (asset export), [repak](https://github.com/trumank/repak) (pak format reference), [mhur_packer](https://github.com/bsly86/mhur_packer), [ultrarumble.com](https://ultrarumble.com/) (character data and images), [Blender](https://www.blender.org/).
