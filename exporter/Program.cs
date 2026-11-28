using CUE4Parse.UE4.Objects.UObject;
// MhurExport - small helper used by MHUR Skin Swapper.
// Reads My Hero Ultra Rumble game files (.pak and .utoc/.ucas) or a single mod .pak
// using CUE4Parse and exports meshes (glTF) and textures (PNG).
//
//   MhurExport list         --paks <dir|file.pak> [--aes 0x..] [--filter Character/] [--recursive]
//   MhurExport export-mesh  --paks <dir> [--aes 0x..] --asset <path> --out <dir>
//   MhurExport export-tex   --paks <dir> [--aes 0x..] --asset <path> --out <file.png>
//   MhurExport export-many  --paks <dir> [--aes 0x..] --list <file with asset paths> --out <dir>
//
// <path> is a package path such as HerovsGame/Content/Character/Ch105/Model/Or/B1_00/Mesh/SK_Ch105_OrB1_00
using CUE4Parse.Compression;
using CUE4Parse.Encryption.Aes;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Objects.Core.Misc;
using CUE4Parse.UE4.Versions;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse_Conversion;
using CUE4Parse_Conversion.Options;
using CUE4Parse_Conversion.Textures;

static class Program
{
    static Dictionary<string, string> ParseArgs(string[] a)
    {
        var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 1; i < a.Length; i++)
        {
            if (a[i].StartsWith("--"))
            {
                var k = a[i][2..];
                var v = (i + 1 < a.Length && !a[i + 1].StartsWith("--")) ? a[++i] : "true";
                d[k] = v;
            }
        }
        return d;
    }

    static DefaultFileProvider Open(Dictionary<string, string> o)
    {
        var dir = o.GetValueOrDefault("paks") ?? throw new ArgumentException("--paks is required");
        if (File.Exists(dir))
        {
            // a single .pak: mount the folder that holds it, but only that file
            var tmp = Path.Combine(Path.GetTempPath(), "mhur_export_" + Guid.NewGuid().ToString("N")[..8]);
            Directory.CreateDirectory(tmp);
            File.Copy(dir, Path.Combine(tmp, Path.GetFileName(dir)));
            dir = tmp;
        }
        var oodle = Path.Combine(AppContext.BaseDirectory, "oo2core_9_win64.dll");
        try
        {
            if (!File.Exists(oodle)) OodleHelper.DownloadOodleDll(ref oodle);
            OodleHelper.Initialize(oodle);
        }
        catch { /* only needed for Oodle-compressed game files */ }

        // Game folder: only the game's own paks (top level). Sub folders such as ~mods are
        // skipped so installed mods never replace the original meshes we read.
        var search = o.ContainsKey("recursive") ? SearchOption.AllDirectories : SearchOption.TopDirectoryOnly;
        var p = new DefaultFileProvider(dir, search,
            new VersionContainer(EGame.GAME_UE4_27), StringComparer.OrdinalIgnoreCase);
        p.Initialize();
        var key = o.GetValueOrDefault("aes");
        p.SubmitKey(new FGuid(), new FAesKey(string.IsNullOrEmpty(key)
            ? "0x0000000000000000000000000000000000000000000000000000000000000000" : key));
        p.PostMount();
        return p;
    }

    static string ObjPath(string asset)
    {
        asset = asset.Replace('\\', '/');
        if (asset.EndsWith(".uasset")) asset = asset[..^7];
        var name = asset[(asset.LastIndexOf('/') + 1)..];
        return asset + "." + name;
    }

    static int Main(string[] args)
    {
        if (args.Length == 0)
        {
            Console.Error.WriteLine("usage: MhurExport list|export-mesh|export-tex|export-many --paks <dir> ...");
            return 2;
        }
        var o = ParseArgs(args);
        try
        {
            using var p = Open(o);
            switch (args[0])
            {
                case "list":
                {
                    var f = o.GetValueOrDefault("filter") ?? "";
                    foreach (var k in p.Files.Keys)
                        if (k.Contains(f, StringComparison.OrdinalIgnoreCase)) Console.WriteLine(k);
                    return 0;
                }
                case "export-mesh":
                    return ExportMesh(p, o["asset"], o["out"]) ? 0 : 1;
                case "export-tex":
                    return ExportTex(p, o["asset"], o["out"]) ? 0 : 1;
                case "export-many":
                {
                    int bad = 0;
                    foreach (var line in File.ReadAllLines(o["list"]))
                    {
                        var parts = line.Split('|');
                        if (parts.Length < 2) continue;
                        try
                        {
                            var ok = parts[0].EndsWith(".png") ? ExportTex(p, parts[1], Path.Combine(o["out"], parts[0]))
                                                              : ExportMesh(p, parts[1], Path.Combine(o["out"], parts[0]));
                            if (!ok) bad++;
                        }
                        catch (Exception e) { Console.Error.WriteLine($"{parts[1]}: {e.Message}"); bad++; }
                    }
                    return bad == 0 ? 0 : 1;
                }
            }
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("ERROR: " + e.Message);
            return 1;
        }
        return 2;
    }

    static bool ExportMesh(DefaultFileProvider p, string asset, string outDir)
    {
        var mesh = p.LoadPackageObject<USkeletalMesh>(ObjPath(asset));
        var opts = new ExportOptions(meshFormat: EMeshFormat.Gltf2, meshQuality: EMeshQuality.Highest,
            exportMaterials: false, exportMorphTargets: false, socketFormat: ESocketFormat.None);
        Directory.CreateDirectory(outDir);
        var session = new ExportSession();
        session.Add(mesh);
        var results = session.RunAsync(outDir, opts, null, CancellationToken.None).GetAwaiter().GetResult();
        var ok = results.Any(r => r.Success);
        foreach (var r in results)
        {
            if (!r.Success) { Console.WriteLine($"FAIL {r.ObjectPath} {r.Error?.Message}"); continue; }
            foreach (var raw in r.DiskFilePaths)
                Console.WriteLine("OK " + FixPath(raw));
        }
        // material slot names, in order, for the Blender step
        var mats = new List<string>();
        foreach (var m in mesh.SkeletalMaterials)
            mats.Add((m.MaterialInterface?.ResolvedObject?.GetPathName() ?? "") + "|" + m.MaterialSlotName.Text);
        File.WriteAllLines(Path.Combine(outDir, mesh.Name + ".materials.txt"), mats);
        // references the UE re-import must recreate (skeleton, physics asset, post-process AnimBP)
        string Ref(string prop)
        {
            try { return mesh.GetOrDefault<FPackageIndex>(prop)?.ResolvedObject?.GetPathName() ?? ""; }
            catch { return ""; }
        }
        var info = new Dictionary<string, object>
        {
            ["mesh"] = mesh.GetPathName(),
            ["skeleton"] = mesh.Skeleton?.ResolvedObject?.GetPathName() ?? "",
            ["physics_asset"] = Ref("PhysicsAsset"),
            ["post_process_anim_blueprint"] = Ref("PostProcessAnimBlueprint"),
            ["materials"] = mesh.SkeletalMaterials.Select(m => new Dictionary<string, string>
            {
                ["slot"] = m.MaterialSlotName.Text,
                ["path"] = m.MaterialInterface?.ResolvedObject?.GetPathName() ?? "",
            }).ToList(),
        };
        File.WriteAllText(Path.Combine(outDir, mesh.Name + ".info.json"),
            System.Text.Json.JsonSerializer.Serialize(info, new System.Text.Json.JsonSerializerOptions { WriteIndented = true }));
        return ok;
    }

    static bool ExportTex(DefaultFileProvider p, string asset, string outFile)
    {
        var tex = p.LoadPackageObject<UTexture2D>(ObjPath(asset));
        var bmp = TextureDecoder.Decode(tex, ETexturePlatform.DesktopMobile);
        if (bmp == null) { Console.WriteLine($"FAIL {asset}"); return false; }
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(outFile))!);
        File.WriteAllBytes(outFile, TextureEncoder.Encode(bmp, ETextureFormat.Png, false, out _));
        Console.WriteLine($"OK {outFile}");
        return true;
    }

    // CUE4Parse builds Windows-style paths; on Linux/macOS they end up as literal file names.
    static string FixPath(string raw)
    {
        if (Path.DirectorySeparatorChar == '\\') return raw;
        var norm = raw.Replace('\\', '/');
        if (!File.Exists(norm) && File.Exists(raw))
        {
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(norm))!);
            File.Move(raw, norm, true);
        }
        return norm;
    }
}
