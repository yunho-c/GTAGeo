// SPDX-License-Identifier: GPL-3.0-or-later
// Inspect only the keys omitted from the original v2 store. Compile separately
// from the production reader so editor and test content cannot enter surveys.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using CodeWalker.GameFiles;
using SharpDX;
using Lod = CodeWalker.GameFiles.rage__eLodType;

partial class Extract
{
    const uint Casting = 1050240972;
    const string TestMap = "bh1_emissive_test_long_0.ymap";
    const string CastingMap = "replay.ymap";

    // The original test archetypes have assetType -1 and assetName 0. Only
    // accept an exact name hash in their own dictionary with matching bounds.
    void InspectTestAsset(Archetype type)
    {
        var key = type.Hash.Hash;
        var source = models[key];
        var def = type.BaseArchetypeDef;
        if ((int)def.assetType != -1 || def.assetName.Hash != 0 ||
            !source.NameLower.StartsWith("bh1_emissive_test_", StringComparison.Ordinal) ||
            Path.GetDirectoryName(source.Path) != Path.GetDirectoryName(type.Ytyp.RpfFileEntry.Path))
            throw new InvalidDataException("Unexpected keyless test asset");
        var model = RpfFile.GetFile<YdrFile>(source).Drawable;
        if (Vector3.Distance(type.BBMin,model.BoundingBoxMin) > .001f ||
            Vector3.Distance(type.BBMax,model.BoundingBoxMax) > .001f)
            throw new InvalidDataException("Test drawable bounds disagree");
        type._BaseArchetypeDef.assetName = key;
    }

    void InspectCasting(string game)
    {
        const string path = "update/x64/dlcpacks/patchday3ng/dlc.rpf";
        var dlc = new RpfFile(Path.Combine(game,path),path);
        dlc.ScanStructure(_ => {}, error => throw new InvalidDataException(error));
        foreach (var e in Entries(dlc).Where(e =>
                     Path.GetFileName(Path.GetDirectoryName(e.Path)) == "dlc_replayeditor_casting.rpf"))
        {
            uint key = JenkHash.GenHash(e.GetShortNameLower());
            switch (Path.GetExtension(e.NameLower))
            {
                case ".ydr": models.TryAdd(key,e); break;
                case ".yft": fragments.TryAdd(key,e); break;
                case ".ytd": textures.TryAdd(key,e); break;
                case ".ytyp": IndexTypes(e,true,types); break;
            }
        }
        if (types.GetValueOrDefault(Casting) is not MloArchetype)
            throw new InvalidDataException("Missing replay editor interior");
    }

    void InspectMissing(string game, string original)
    {
        var missing = JsonSerializer.Deserialize<Dictionary<uint,int>>(
            File.ReadAllText(Path.Combine(original,"audit","unavailable.json")));
        foreach (var line in File.ReadLines(Path.Combine(original,"census","definition-audit.csv")).Skip(1))
        {
            var row = line.Split(',');
            missing.Add(uint.Parse(row[0]),int.Parse(row[1]));
        }
        var sites = new List<object>();
        var intact = new HashSet<uint>();
        var intactMaps = new HashSet<RpfEntry>();
        var testKeys = new HashSet<uint>();
        var byHash = maps.ToLookup(f => JenkHash.GenHash(f.GetShortNameLower()));
        foreach (var f in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(f);
            if (map.AllEntities == null) continue;
            foreach (var e in Entities(map,Vector3.Zero,float.MaxValue))
            {
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                uint key = e.CEntityDef.archetypeName;
                if (!missing.ContainsKey(key)) continue;
                missing[key]--;
                string method, asset = null, start = null, end = null;
                float[] min = null, max = null;
                if (types.TryGetValue(key,out var t))
                {
                    if (t.Hash.Hash != key) throw new InvalidDataException("Placement hash changed");
                    if (f.NameLower == TestMap)
                    {
                        if (testKeys.Add(key)) InspectTestAsset(t);
                        method = "offshore_test";
                    }
                    else
                    {
                        method = composites.ContainsKey(key) ? "start_model" : "skin_bind";
                        intact.Add(key);
                        intactMaps.Add(f);
                    }
                    var models = Drawables(t,out var src);
                    if (models.Length != 1 || models[0].Model.DrawableModels.High.Any(p =>
                        !RestPose(models[0].Model,p,out _,out _) || (method=="skin_bind" && p.HasSkin==0)))
                        throw new InvalidDataException("Incomplete pose for "+key);
                    asset = src.NameLower;
                    min = Components(t.BBMin);
                    max = Components(t.BBMax);
                }
                else if (composites.TryGetValue(key,out var c) && c.StartImapFile.Hash != 0)
                {
                    method = "map_controller";
                    start = byHash[c.StartImapFile.Hash].Single().NameLower;
                    end = byHash[c.EndImapFile.Hash].Single().NameLower;
                }
                else if (key == Casting && e.IsMlo && f.NameLower == CastingMap) method = "editor_set";
                else throw new InvalidDataException("Unclassified placement "+key);
                sites.Add(new {map=f.NameLower,entity=e.Index,interior=e.MloParent?.Index,hash=key,
                               position=Components(e.Position),scale=Components(e.Scale),method,asset,start,end,min,max});
            }
        }
        if (missing.Values.Any(n=>n!=0)) throw new InvalidDataException("Changed placement inventory");
        File.WriteAllText(Path.Combine(root,"placements.json"),JsonSerializer.Serialize(sites));

        // Export the in-world geometry before indexing any DLC. Retain the
        // MLO parents so the game library can place the selected children.
        var allMaps = maps.ToArray();
        void SelectMaps(Func<RpfEntry,bool> keep)
        {
            maps.Clear();
            maps.AddRange(allMaps.Where(keep));
        }
        SelectMaps(intactMaps.Contains);
        string Scene(string name) => Path.Combine(root,"scenes",name);
        Survey(Scene("intact"),10000,new double[]{0,0,0},only:intact);
        SelectMaps(f=>f.NameLower==TestMap);
        Survey(Scene("offshore"),300,new double[]{-3220,-2096,100},only:testKeys);
        InspectCasting(game);
        SelectMaps(f=>f.NameLower==CastingMap);
        Survey(Scene("casting"),200,new double[]{0,0,500});
    }

    public static void Recover(string[] args)
    {
        if (args.Length!=4) throw new ArgumentException("GAME SHADERS ORIGINAL_V2 OUTPUT");
        if (Directory.Exists(args[3])) throw new IOException("Choose a fresh output directory");
        Directory.CreateDirectory(args[3]);
        new Extract(args[0],args[1],args[3],true,true,true,new HashSet<string>()).InspectMissing(args[0],args[2]);
    }
}

class Recovery
{
    static void Main(string[] args) => Extract.Recover(args);
}
