// SPDX-License-Identifier: GPL-3.0-or-later
// Offline verification utility. Compile with the same Extract.cs and World.cs as the store.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.Json;
using System.Xml.Linq;
using CodeWalker.GameFiles;
using SharpDX;
using Lod = CodeWalker.GameFiles.rage__eLodType;

partial class Extract
{
    static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidDataException(message);
    }

    // Enumerate every authored HD placement, without any camera or grid test.
    void Census(string game, string output)
    {
        var counts = new Dictionary<uint,int>();
        var unknown = new Dictionary<uint,int>();
        var controllers = new List<object>();
        var mapNames = maps.ToLookup(e => JenkHash.GenHash(e.GetShortNameLower()));
        int invalid = 0, candidates = 0, supplemental = 0, grassBatches = 0;
        long instances = 0;
        var grassMin = new Vector3(float.MaxValue);
        var grassMax = new Vector3(float.MinValue);
        using var fingerprint = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var min = new Vector3(float.MaxValue);
        var max = new Vector3(float.MinValue);
        foreach (var entry in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(entry);
            var grass = new List<object>();
            Grass(grass, map, entry.NameLower, Vector3.Zero, float.MaxValue);
            foreach (var row in grass) fingerprint.AppendData(JsonSerializer.SerializeToUtf8Bytes(row));
            if (map.GrassInstanceBatches != null)
                foreach (var b in map.GrassInstanceBatches)
                {
                    if (!b.Instances.Any()) continue;
                    instances += b.Instances.Length;
                    grassBatches++;
                    grassMin = Vector3.Min(grassMin, b.AABBMin);
                    grassMax = Vector3.Max(grassMax, b.AABBMax);
                }
            if (map.AllEntities == null) continue;
            foreach (var e in Entities(map, Vector3.Zero, float.MaxValue))
            {
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                candidates++;
                if (!types.TryGetValue(e.CEntityDef.archetypeName, out var type))
                {
                    uint id = e.CEntityDef.archetypeName.Hash;
                    if (composites.TryGetValue(id, out var c) && c.StartImapFile.Hash != 0 &&
                        mapNames[c.StartImapFile.Hash].SingleOrDefault() is RpfEntry start)
                    {
                        controllers.Add(new { map = entry.NameLower, entity = e.Index, hash = id,
                            name = c.Name.ToString(), start = start.NameLower,
                            end = mapNames[c.EndImapFile.Hash].SingleOrDefault()?.NameLower });
                        continue;
                    }
                    unknown[id] = unknown.GetValueOrDefault(id) + 1;
                    continue;
                }
                if (e.Scale.X <= 0 || e.Scale.Y <= 0 || e.Scale.Z <= 0) { invalid++; continue; }
                var (lo,hi) = Bounds.From(type).Extents(e);
                min = Vector3.Min(min,lo);
                max = Vector3.Max(max,hi);
                uint key = type.Hash.Hash;
                if (supplementalTypes.Contains(key)) supplemental++;
                counts[key] = counts.GetValueOrDefault(key) + 1;
            }
        }
        var common = new RpfFile(Path.Combine(game,"common.rpf"), "common.rpf");
        common.ScanStructure(_ => {}, error => throw new InvalidDataException(error));
        var file = Entries(common).Single(p => p.NameLower == "heightmap.dat");
        var h = RpfFile.GetFile<HeightmapFile>(file);
        var water = common.AllEntries.OfType<RpfFileEntry>().Single(e =>
            e.Path.EndsWith(@"gta5\water.xml", StringComparison.OrdinalIgnoreCase));
        var quads = XDocument.Load(new MemoryStream(common.ExtractFile(water))).Root.Element("WaterQuads");
        Save(Path.Combine(output, "water.json"), quads.Elements("Item")
            .Where(q => !(bool)q.Element("IsInvisible").Attribute("value"))
            .Select(q => new[]{"minX","maxX","minY","maxY","z"}.Select(k => (float)q.Element(k).Attribute("value"))));
        File.WriteAllBytes(Path.Combine(output,"height.u8"), h.MaxHeights);
        Save(Path.Combine(output,"counts.json"), counts);
        Save(Path.Combine(output,"map-controllers.json"), controllers);
        Save(Path.Combine(output,"schedules.json"), types.Values.OfType<TimeArchetype>()
            .ToDictionary(t => t.Hash.Hash, t => t.TimeFlags));
        Save(Path.Combine(output,"supplemental.json"), supplementalTypes);
        Save(Path.Combine(output,"census.json"), new {
            grass_sha256 = Convert.ToHexString(fingerprint.GetHashAndReset()).ToLowerInvariant(),
            supplemental, grassBatches, instances, grassMin=Components(grassMin), grassMax=Components(grassMax),
            maps = maps.Count, candidates, map_controllers = controllers.Count, unknown = unknown.Values.Sum(),
            invalid, known = counts.Values.Sum(), types = counts.Count,
            min = Components(min), max = Components(max), height = new {
                file = file.Path, width = h.Width, height = h.Height, min = Components(h.BBMin), max = Components(h.BBMax)
            }
        });
        using var writer = new StreamWriter(Path.Combine(output, "definition-audit.csv"));
        writer.WriteLine("type_hash,placements");
        foreach (var p in unknown.OrderByDescending(p => p.Value))
            writer.WriteLine($"{p.Key},{p.Value}");
    }

    // Clip the actual triangles to a closed XY rectangle, including vertical
    // faces and sub-sample slivers. Four clips can turn a triangle into a heptagon.
    static float Peak(Vector3 a, Vector3 b, Vector3 c, float[] rect)
    {
        Span<Vector3> polygon = stackalloc Vector3[8], next = stackalloc Vector3[8];
        polygon[0]=a; polygon[1]=b; polygon[2]=c;
        int n=3;
        for (int edge=0;edge<4;edge++)
        {
            int count=0;
            var from=polygon[n-1];
            float start=(edge<2 ? from.X : from.Y)-rect[edge];
            if ((edge&1)!=0) start=-start;
            for (int i=0;i<n;i++)
            {
                var to=polygon[i];
                float end=(edge<2 ? to.X : to.Y)-rect[edge];
                if ((edge&1)!=0) end=-end;
                if ((start<0 && end>0) || (end<0 && start>0))
                    next[count++]=from+(to-from)*(start/(start-end));
                if (end>=0) next[count++]=to;
                from=to;
                start=end;
            }
            if (count==0) return float.NegativeInfinity;
            next.Slice(0,count).CopyTo(polygon);
            n=count;
        }
        float peak=float.NegativeInfinity;
        for (int i=0;i<n;i++) peak=Math.Max(peak, polygon[i].Z);
        return peak;
    }

    static void Refine(string folder, string bounds, string output)
    {
        var w = Read<World>(Path.Combine(folder,"world.json"));
        var results = new List<object>();
        using var pack = File.OpenRead(Path.Combine(folder,"assets.bin"));
        foreach (var r in Read<float[][]>(bounds))
        {
            var ids = new HashSet<int>();
            for (int x=Cell(r[0]-.01f,w.width);x<=Cell(r[1]+.01f,w.width);x++)
                for (int y=Cell(r[2]-.01f,w.width);y<=Cell(r[3]+.01f,w.width);y++)
                    ids.UnionWith(Read<int[]>(Path.Combine(folder,"tiles",$"{x}_{y}.json")));
            float peak=float.NegativeInfinity;
            string name=null;
            foreach (int id in ids)
            {
                var p = w.placements[id];
                var e = p.transform.Entity();
                var asset = w.assets[p.hash];
                var (lo,hi) = asset.box.Extents(e);
                if (hi.X<r[0] || lo.X>r[1] || hi.Y<r[2] || lo.Y>r[3]) continue;
                foreach (var part in asset.groups.Where(part => Visible(asset,part,PreviewHour)))
                {
                    var local=part.Local(pack);
                    var v=new Vector3[local.Length];
                    for (int i=0;i<v.Length;i++)
                        v[i]=Vector3.Transform(local[i] * e.Scale, e.Orientation) + e.Position;
                    var ix=part.geometry.IndexBuffer.Indices;
                    for (int i=0;i<ix.Length;i+=3)
                    {
                        var a=v[ix[i]]; var b=v[ix[i+1]]; var c=v[ix[i+2]];
                        var upper=Vector3.Max(a,Vector3.Max(b,c));
                        if (upper.Z<=peak || upper.X<r[0] || upper.Y<r[2]) continue;
                        var lower=Vector3.Min(a,Vector3.Min(b,c));
                        if (lower.X>r[1] || lower.Y>r[3]) continue;
                        var z=Peak(a,b,c,r);
                        if (z>peak) { peak=z; name=asset.name; }
                    }
                    part.geometry=null;
                    part.positions=null;
                }
            }
            Require(float.IsFinite(peak),"No triangle in sampled cell");
            results.Add(new {bounds=r, peak, name});
        }
        Save(Path.Combine(output,"peaks.json"),results);
    }

    // A diagnostic of the highest visible triangle at each 4 m sample. No
    // inferred waterline, camera coverage or texture transparency is baked in.
    class Elevation
    {
        public const int step = 4;
        public int x0, y0, width, height;
        public float[] z;
        public Elevation(int x, int y, int w, int h)
        {
            x0=x; y0=y; width=w/step; height=h/step;
            z = new float[width*height];
            Array.Fill(z, float.NegativeInfinity);
        }
        public void Draw(Vector3[] src, ushort[] ix, YmapEntityDef e)
        {
            var v = new Vector3[src.Length];
            for (int i=0; i<v.Length; ++i)
            {
                var p = Vector3.Transform(src[i] * e.Scale, e.Orientation) + e.Position;
                v[i] = new Vector3((p.X-x0)/step-.5f, (p.Y-y0)/step-.5f, p.Z);
            }
            for (int i=0; i<ix.Length; i+=3)
            {
                var a=v[ix[i]]; var b=v[ix[i+1]]; var c=v[ix[i+2]];
                var lo=Vector3.Min(a,Vector3.Min(b,c));
                var hi=Vector3.Max(a,Vector3.Max(b,c));
                int x1=Math.Max(0,(int)MathF.Ceiling(lo.X)), x2=Math.Min(width-1,(int)MathF.Floor(hi.X));
                int y1=Math.Max(0,(int)MathF.Ceiling(lo.Y)), y2=Math.Min(height-1,(int)MathF.Floor(hi.Y));
                if (x2<x1 || y2<y1) continue;
                var ab=b-a; var ac=c-a;
                double det=(double)ab.X*ac.Y-(double)ac.X*ab.Y;
                if (Math.Abs(det)<1e-10) continue;
                for (int y=y1; y<=y2; ++y)
                    for (int x=x1; x<=x2; ++x)
                    {
                        double dx=x-a.X, dy=y-a.Y;
                        double u=(dx*ac.Y-dy*ac.X)/det, t=(ab.X*dy-ab.Y*dx)/det;
                        if (u<0 || t<0 || u+t>1) continue;
                        int k=y*width+x;
                        z[k]=Math.Max(z[k],(float)(a.Z+u*ab.Z+t*ac.Z));
                    }
            }
        }
    }

    static void AuditGrass(string folder, string census)
    {
        var reference = Read<JsonElement>(Path.Combine(census, "census.json"));
        var blocks = Read<List<GrassBlock>>(Path.Combine(folder,"grass.json"));
        Require(blocks.Count == reference.GetProperty("grassBatches").GetInt32(), "Grass batch count differs");
        using var stream = File.OpenRead(Path.Combine(folder,"grass.bin"));
        using var fingerprint = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (var b in blocks)
        {
            Require(b.offset == stream.Position && b.length > 0 && b.length % 16 == 0, "Invalid grass block");
            var data = new byte[b.length];
            stream.ReadExactly(data);
            var row = b.meta.ToDictionary(k => k.Key, k => (object)k.Value);
            row.Add("instances",data);
            fingerprint.AppendData(JsonSerializer.SerializeToUtf8Bytes(row));
        }
        Require(stream.Position == stream.Length && stream.Length == reference.GetProperty("instances").GetInt64()*16,
                "Incorrect grass payload size");
        var sha = Convert.ToHexString(fingerprint.GetHashAndReset()).ToLowerInvariant();
        Require(sha == reference.GetProperty("grass_sha256").GetString(), "Grass metadata or packed records differ");
        Console.WriteLine($"Checked {blocks.Count} batches and {stream.Length/16} procedural placements");
    }

    static void Audit(string folder, string census, string output)
    {
        AuditGrass(folder, census);
        var supplemental = Read<HashSet<uint>>(Path.Combine(census,"supplemental.json"));
        var schedules = Read<Dictionary<uint,uint>>(Path.Combine(census,"schedules.json"));
        var counts = Read<Dictionary<uint,int>>(Path.Combine(census,"counts.json"));
        var w = Read<World>(Path.Combine(folder,"world.json"));
        Require(w.format==Format && w.width==128, "Unexpected geometry format");
        var cells=w.tiles.ToDictionary(k => (int.Parse(k.Split('_')[0]),int.Parse(k.Split('_')[1])),
                                       k => new List<int>());
        int left=cells.Keys.Min(k=>k.Item1), bottom=cells.Keys.Min(k=>k.Item2);
        int right=1+cells.Keys.Max(k=>k.Item1), top=1+cells.Keys.Max(k=>k.Item2);
        Require((right-left)*(top-bottom)==cells.Count, "Incomplete land grid");
        var raster = new Elevation(left*w.width, bottom*w.width, (right-left)*w.width, (top-bottom)*w.width);
        var instances = w.assets.Keys.ToDictionary(key=>key,key=>new List<Transform>());
        for (int i=0;i<w.placements.Count;i++)
        {
            var p=w.placements[i];
            Require(p.map>=0 && p.map<w.maps.Count, "Invalid map ID");
            var (lo,hi)=w.assets[p.hash].box.Extents(p.transform.Entity());
            int x1=Cell(lo.X-.01f,w.width), x2=Cell(hi.X+.01f,w.width);
            int y1=Cell(lo.Y-.01f,w.width), y2=Cell(hi.Y+.01f,w.width);
            Require(x1>=left && x2<right && y1>=bottom && y2<top, "Clipped placement");
            for(int x=x1;x<=x2;x++)
                for(int y=y1;y<=y2;y++) cells[(x,y)].Add(i);
            instances[p.hash].Add(p.transform);
        }
        var sizes=new Dictionary<string,int>();
        foreach (var ((x,y), expected) in cells)
        {
            string key=$"{x}_{y}";
            var actual=Read<int[]>(Path.Combine(folder,"tiles",key+".json"));
            Require(expected.SequenceEqual(actual), "Tile membership or order differs for "+key);
            sizes.Add(key,actual.Length);
        }
        Console.WriteLine($"Checked {w.placements.Count} placements in {cells.Count} tiles");
        var textures=new HashSet<string>(Directory.EnumerateFiles(Path.Combine(folder,"textures"))
            .Select(p=>Path.GetFileName(p)));
        var masks=new DirectoryInfo(Path.Combine(folder,"masks")).EnumerateFiles()
            .ToDictionary(f=>f.Name,f=>f.Length);
        long faces=0, visible=0, vertices=0, parts=0;
        int x64c=0, cloth=0, timed=0;
        long clothFaces=0;
        using var pack=File.OpenRead(Path.Combine(folder,"assets.bin"));
        foreach (var (hash,asset) in w.assets)
        {
            var placements=instances[hash];
            Require(placements.Count==counts[hash], "Placement count differs for "+asset.name);
            Require(supplemental.Contains(hash)==asset.supplemental, "Supplemental tag differs");
            Require(asset.timeFlags==(schedules.TryGetValue(hash,out var flags) ? (uint?)flags : null),
                    "Time flags differ for "+asset.name);
            if (asset.supplemental) x64c+=placements.Count;
            if (asset.groups.Any(p=>p.cloth)) cloth+=placements.Count;
            if (asset.timeFlags.HasValue) timed+=placements.Count;
            counts.Remove(hash);
            foreach (var part in asset.groups)
            {
                Require(part.offset==pack.Position && part.indices%3==0, "Invalid buffer layout");
                var local=part.Local(pack);
                var ix=part.geometry.IndexBuffer.Indices;
                Require(!ix.Any(i=>i>=local.Length), "Invalid triangle indices");
                Require(!local.Any(p=>!float.IsFinite(p.X)||!float.IsFinite(p.Y)||!float.IsFinite(p.Z)),
                        "Non-finite position");
                parts++; vertices+=local.Length; faces+=ix.Length/3;
                if(part.cloth) clothFaces+=(long)placements.Count*(ix.Length/3);
                var material=part.material;
                foreach(var sampler in material.GetProperty("maps").EnumerateObject())
                    if(sampler.Value.ValueKind!=System.Text.Json.JsonValueKind.Null)
                        Require(textures.Contains(sampler.Value.GetProperty("file").GetString()),"Missing DDS");
                foreach(string channel in new[]{"height","alpha"})
                {
                    var m=material.GetProperty(channel);
                    if(m.ValueKind==System.Text.Json.JsonValueKind.Null) continue;
                    long pixels=m.GetProperty("width").GetInt64()*m.GetProperty("height").GetInt64();
                    Require(masks[m.GetProperty("path").GetString()]==pixels, "Invalid mask length");
                }
                if(Visible(asset,part,PreviewHour))
                {
                    visible+=(long)placements.Count*(ix.Length/3);
                    foreach(var t in placements) raster.Draw(local,ix,t.Entity());
                }
                part.geometry=null;
                part.positions=null;
            }
        }
        Require(pack.Position==pack.Length, "Unreferenced packed bytes");
        using(var file = new FileStream(Path.Combine(output,"surface.f32"), FileMode.CreateNew))
            file.Write(MemoryMarshal.AsBytes(raster.z.AsSpan()));
        Save(Path.Combine(output,"membership.json"),sizes);
        Save(Path.Combine(output,"unavailable.json"),counts);
        Save(Path.Combine(output,"structure.json"),new {
            supplemental_placements=x64c, cloth_placements=cloth, timed_placements=timed, cloth_faces=clothFaces,
            supplemental_assets=w.assets.Values.Count(a=>a.supplemental),
            timed_assets=w.assets.Values.Count(a=>a.timeFlags.HasValue),
            cloth_assets=w.assets.Values.Count(a=>a.groups.Any(p=>p.cloth)),
            maps=w.maps.Count, placements=w.placements.Count, assets=w.assets.Count,
            unavailable_types=counts.Count, unavailable_placements=counts.Values.Sum(),
            parts, vertices, faces, visible, textures=textures.Count, masks=masks.Count, tiles=cells.Count,
            nonempty=sizes.Count(p=>p.Value>0), references=sizes.Values.Sum(),
            surface=new {raster.x0, raster.y0, raster.width, raster.height, step=Elevation.step}
        });
        Console.WriteLine($"Checked {faces} archetype faces and sampled {visible} placed triangles");
    }

    public static void CheckLand(string[] args)
    {
        Require(args.Length==4, "Specify census GAME SHADERS OUT, audit WORLD CENSUS OUT or refine WORLD BOUNDS OUT");
        Directory.CreateDirectory(args[3]);
        if(args[0]=="census")
            new Extract(args[1],args[2],args[3],true,true,true,new HashSet<string>()).Census(args[1],args[3]);
        else if(args[0]=="audit") Audit(args[1],args[2],args[3]);
        else if(args[0]=="refine") Refine(args[1],args[2],args[3]);
        else throw new ArgumentException("Unknown action");
    }
}

class LandCheck
{
    static void Main(string[] args) => Extract.CheckLand(args);
}
