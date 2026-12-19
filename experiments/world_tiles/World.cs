// SPDX-License-Identifier: GPL-3.0-or-later
// Compiled alongside an experiment-local partial copy of the repaired Extract class.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using CodeWalker.GameFiles;
using SharpDX;
using Lod = CodeWalker.GameFiles.rage__eLodType;

partial class Extract
{
    const string Format = "gtageo-world-tiles-v2";
    const int PreviewHour = 11;
    const string Policy = "hourly-lamps-tree-alpha-v3";
    static readonly string[] Proxies = {"dt1_02_rfl_proxy.ydr", "sm_20_tun1_reflect.ydr"};
    static readonly JsonSerializerOptions Schema = new() { IncludeFields = true };
    static void Save(string path, object data)
    {
        using var file = new FileStream(path, FileMode.CreateNew);
        JsonSerializer.Serialize(file, data, Schema);
    }
    static T Read<T>(string path)
    {
        using var file = File.OpenRead(path);
        return JsonSerializer.Deserialize<T>(file, Schema);
    }

    // Objects retain their original map order. Large objects span cells by reference.
    class World
    {
        public string format;
        public string placementPolicy;
        public int width;
        public Dictionary<uint, Asset> assets = new();
        public List<Placement> placements = new();
        public List<MapBox> maps = new();
        public List<string> tiles = new();
    }

    class Correction
    {
        public string map { get; set; }
        public int entity { get; set; }
        public uint hash { get; set; }
        public uint flags { get; set; }
        public float[] position { get; set; }
        public float[] original { get; set; }
        public float[] rotation { get; set; }
    }

    class Catalog
    {
        public string format { get; set; }
        public List<Correction> changes { get; set; }
    }

    // Reuse a packed world's local High assets and packed grass verbatim.
    // Recompute the broad phase too, since a rotated box can cross a tile edge.
    static void Upgrade(string source, string catalog, string output)
    {
        var data = Read<Catalog>(catalog);
        var world = Read<World>(Path.Combine(source,"world.json"));
        if (data.format != PlacementPolicy || world.format != Format || world.placementPolicy != null)
            throw new InvalidDataException("Expected a matching catalog and an uncorrected v2-format world");
        var changes = data.changes.ToDictionary(c => (c.map,c.entity));
        var cells = world.tiles.ToDictionary(k => (int.Parse(k.Split('_')[0]),int.Parse(k.Split('_')[1])),
                                             k => new List<int>());
        int count=0;
        for (int i=0; i<world.placements.Count; ++i)
        {
            var p = world.placements[i];
            var map = world.maps[p.map].name;
            var t = p.transform;
            if (p.interior == null && changes.TryGetValue((map,p.entity), out var c))
            {
                if (c.hash != p.hash || !t.position.SequenceEqual(c.position) ||
                    !t.rotation.SequenceEqual(c.original) || (c.flags & 1) != 0 ||
                    !c.rotation.SequenceEqual(YawRotation(new Quaternion(c.original), c.flags).ToArray()))
                    throw new InvalidDataException($"Placement mismatch at {map} entity {p.entity}");
                t.rotation = c.rotation;
                ++count;
            }
            var (lo, hi) = world.assets[p.hash].box.Extents(t.Entity());
            foreach (var list in Overlap(cells,world.width,lo,hi)) list.Add(i);
        }
        world.placementPolicy = PlacementPolicy;
        var tiles = Directory.CreateDirectory(Path.Combine(output,"tiles")).FullName;
        foreach (var ((x,y), list) in cells) Save(Path.Combine(tiles, $"{x}_{y}.json"), list);
        Save(Path.Combine(output,"world.json"),world);
        Save(Path.Combine(output,"policy.json"), new {surface_policy=Policy, preview_hour=PreviewHour,
            placement_policy=PlacementPolicy, excluded_proxy_assets=Proxies, time_flags_source="embedded", format=Format});
        Console.WriteLine($"{count} corrected rotations, {world.placements.Count} placements, " +
                          $"{cells.Count} tiles, {cells.Values.Sum(x=>x.Count)} references");
    }
    class MapBox
    {
        public string name;
        public float[] min, max;
    }
    class Transform
    {
        public float[] position, scale, rotation;
        public static Transform From(YmapEntityDef e)
        {
            var q = e.Orientation;
            return new Transform { position = Components(e.Position), scale = Components(e.Scale),
                rotation = new[] {q.X, q.Y, q.Z, q.W} };
        }
        public YmapEntityDef Entity() => new YmapEntityDef { Position = new Vector3(position),
            Scale = new Vector3(scale), Orientation = new Quaternion(rotation) };
    }
    class Bounds
    {
        public float[] min, max;
        public static Bounds From(Archetype t) => new Bounds {min=Components(t.BBMin), max=Components(t.BBMax)};
        public bool Near(YmapEntityDef e, Vector3 center, float radius)
        {
            var local = Vector3.Transform(center - e.Position, Quaternion.Invert(e.Orientation));
            var nearest = Vector3.Clamp(local, new Vector3(min) * e.Scale, new Vector3(max) * e.Scale);
            return Vector3.Distance(local, nearest) <= radius;
        }
        public (Vector3, Vector3) Extents(YmapEntityDef e)
        {
            Vector3 lo = new Vector3(float.MaxValue), hi = new Vector3(float.MinValue);
            for (int i = 0; i < 8; ++i)
            {
                var p = new Vector3(((i&1)==0 ? min : max)[0], ((i&2)==0 ? min : max)[1],
                                    ((i&4)==0 ? min : max)[2]);
                var world = Vector3.Transform(p * e.Scale, e.Orientation) + e.Position;
                lo = Vector3.Min(lo, world);
                hi = Vector3.Max(hi, world);
            }
            return (lo, hi);
        }
    }
    class Placement
    {
        public int map, entity;
        public int? interior;
        public string level;
        public uint hash;
        public Transform transform, parent;
        public Bounds parentBox;
    }
    class Asset
    {
        public string name;
        public uint? timeFlags;
        public bool supplemental;
        public Bounds box;
        public int[] lod;
        public List<Part> groups = new();
    }
    class Part
    {
        public bool cloth;
        public long offset;
        public int vertices, indices, mask;
        public ushort stride, shader;
        public uint flags;
        public byte components;
        public ulong types;
        public ushort[] bones;
        public object pose;
        public float[] rest;
        public JsonElement material;
        [JsonIgnore] public DrawableGeometry geometry;
        [JsonIgnore] public Vector3[] positions;

        public DrawableGeometry Load(Stream pack)
        {
            if (geometry != null) return geometry;
            var raw = new byte[checked(vertices * stride)];
            var ix = new ushort[indices];
            pack.Position = offset;
            pack.ReadExactly(raw);
            pack.ReadExactly(MemoryMarshal.AsBytes(ix.AsSpan()));
            var decl = new VertexDeclaration {Flags=flags, Stride=stride, Count=components,
                                              Types=(VertexDeclarationTypes)types};
            geometry = new DrawableGeometry {ShaderID=shader, BoneIds=bones,
                VertexData=new VertexData {VertexStride=stride, VertexCount=vertices, Info=decl, VertexBytes=raw},
                IndexBuffer=new IndexBuffer {Indices=ix}};
            return geometry;
        }
        public Vector3[] Local(Stream pack)
        {
            if (positions != null) return positions;
            var data = Load(pack).VertexData;
            var matrix = rest == null ? Matrix.Identity : new Matrix(rest);
            positions = new Vector3[vertices];
            for (int i = 0; i < vertices; i++)
            {
                var p = data.GetVector3(i, (int)VertexSemantics.Position);
                positions[i] = rest == null ? p : Vector3.TransformCoordinate(p, matrix);
            }
            return positions;
        }
    }

    static int Cell(float x, int width) => checked((int)Math.Floor((double)x / width));
    static IEnumerable<string> Cells(Vector3 center, float radius, int width)
    {
        if (!float.IsFinite(radius) || radius <= 0 || width < 1)
            throw new ArgumentException("Invalid tile width or radius");
        for (int x=Cell(center.X-radius,width); x<=Cell(center.X+radius,width); ++x)
            for (int y=Cell(center.Y-radius,width); y<=Cell(center.Y+radius,width); ++y)
            {
                float dx = center.X - Math.Clamp(center.X, x*width, (x+1)*width);
                float dy = center.Y - Math.Clamp(center.Y, y*width, (y+1)*width);
                if (dx*dx + dy*dy <= radius*radius) yield return $"{x}_{y}";
            }
    }

    // An XY broad phase only. Exact selection happens at query time in map, parent
    // and finally asset coordinates. The small pad protects against edge roundoff.
    static IEnumerable<List<int>> Overlap(Dictionary<(int,int), List<int>> cells, int width,
                                           Vector3 lo, Vector3 hi)
    {
        int left=Cell(lo.X-.01f,width), right=Cell(hi.X+.01f,width);
        int bottom=Cell(lo.Y-.01f,width), top=Cell(hi.Y+.01f,width);
        if ((right-left+1L)*(top-bottom+1L) > cells.Count)
        {
            foreach (var ((x,y),list) in cells)
                if (x>=left && x<=right && y>=bottom && y<=top) yield return list;
        }
        else
            for (int x=left; x<=right; ++x)
                for (int y=bottom; y<=top; ++y)
                    if (cells.TryGetValue((x,y), out var list)) yield return list;
    }

    Asset Pack(Archetype type, Stream output, string masks)
    {
        var models = Drawables(type, out var source);
        if (!models.Any(p => p.Model.DrawableModels?.High != null)) return null;
        var asset = new Asset {name=source.NameLower, box=Bounds.From(type), lod=new int[4],
            timeFlags=type is TimeArchetype timed ? timed.TimeFlags : null,
            supplemental=supplementalTypes.Contains(type.Hash)};
        foreach (var (drawable, _) in models)
        {
            var lod = drawable.DrawableModels;
            asset.lod[0] += Triangles(lod?.High);
            asset.lod[1] += Triangles(lod?.Med);
            asset.lod[2] += Triangles(lod?.Low);
            asset.lod[3] += Triangles(lod?.VLow);
        }
        foreach (var (model, cloth) in models)
        foreach (var part in model.DrawableModels?.High ?? Array.Empty<DrawableModel>())
        {
            if (!RestPose(model, part, out var rest, out var pose)) continue;
            foreach (var g in part.Geometries)
            {
                var v = g.VertexData;
                if (v == null || g.Shader == null) continue;
                var ix = g.IndexBuffer.Indices;
                if (v.VertexStride != v.Info.Stride || ix.Length % 3 != 0 || ix.Any(i => i >= v.VertexCount))
                    throw new InvalidDataException($"Invalid geometry in {source.NameLower}");
                asset.groups.Add(new Part {offset=output.Position, vertices=v.VertexCount, indices=ix.Length,
                    stride=v.Info.Stride, flags=v.Info.Flags, components=v.Info.Count, types=(ulong)v.Info.Types,
                    shader=g.ShaderID, bones=g.BoneIds, mask=part.RenderMask, pose=pose, cloth=cloth,
                    rest=rest.IsIdentity ? null : rest.ToArray(),
                    material=JsonSerializer.SerializeToElement(Material(masks, g.Shader, model, type))});
                output.Write(v.VertexBytes, 0, checked(v.VertexStride * v.VertexCount));
                output.Write(MemoryMarshal.AsBytes(ix.AsSpan()));
            }
        }
        return asset;
    }

    static bool Visible(Asset asset, Part part, int hour)
    {
        int bucket = part.material.GetProperty("bucket").GetInt32();
        string shader = part.material.GetProperty("name").GetString();
        return (part.mask & 1) != 0 && (bucket == 0 || bucket == 3) &&
            !shader.Contains("shadow_proxy") && shader != "cable.sps" &&
            !(shader == "emissivenight_geomnightonly.sps" && hour >= 6 && hour < 20) &&
            !Proxies.Contains(asset.name) && (!asset.timeFlags.HasValue || (asset.timeFlags.Value & (1u << hour)) != 0);
    }

    // Keep packed procedural records separate from renderable geometry. Preserve
    // the direct reader's map and batch order, even for maps without entities.
    class GrassBlock
    {
        public long offset;
        public int length;
        public Dictionary<string,JsonElement> meta;
        [JsonIgnore] public Vector3 lower, upper;
        public Vector3 Bound(string key) => new Vector3(meta[key].Deserialize<float[]>());
    }

    void PackGrass(YmapFile map, string name, List<GrassBlock> blocks, Stream output,
                   Dictionary<(int,int),List<int>> cells, int width)
    {
        if (map.GrassInstanceBatches == null) return;
        var rows = new List<object>();
        Grass(rows, map, name, Vector3.Zero, float.MaxValue);
        foreach (var row in rows)
        {
            var block = new GrassBlock {meta=JsonSerializer.SerializeToElement(row).EnumerateObject()
                .ToDictionary(k => k.Name, k => k.Value)};
            // Include the uncertainty halo even when a camera disc is tangent to a tile edge.
            if (!Overlap(cells,width,block.Bound("min")-Vector3.One,block.Bound("max")+Vector3.One).Any()) continue;
            var data = block.meta["instances"].GetBytesFromBase64();
            if (data.Length % 16 != 0) throw new InvalidDataException("Invalid grass record");
            block.meta.Remove("instances");
            // Deep copy just the metadata. JsonElement retains its entire source document.
            block.meta = JsonSerializer.Deserialize<Dictionary<string,JsonElement>>(JsonSerializer.Serialize(block.meta));
            block.offset = output.Position;
            block.length = data.Length;
            output.Write(data);
            blocks.Add(block);
        }
    }

    static Vector3 Center(double[] xyz)
    {
        if (xyz.Length != 3 || xyz.Any(v => !float.IsFinite((float)v))) throw new ArgumentException("Invalid center");
        return new Vector3((float)xyz[0], (float)xyz[1], (float)xyz[2]);
    }

    void Tile(IEnumerable<double[]> centers, int width, float radius)
    {
        var world = new World {format=Format, width=width, placementPolicy=PlacementPolicy};
        world.tiles.AddRange(centers.SelectMany(c => Cells(Center(c), radius, width))
                                   .Distinct().OrderBy(k => k, StringComparer.Ordinal));
        var cells = world.tiles.ToDictionary(k => (int.Parse(k.Split('_')[0]),int.Parse(k.Split('_')[1])),
                                             k => new List<int>());
        Directory.CreateDirectory(Path.Combine(root, "textures"));
        string masks = Directory.CreateDirectory(Path.Combine(root, "masks")).FullName;
        string tiles = Directory.CreateDirectory(Path.Combine(root, "tiles")).FullName;
        using var output = new FileStream(Path.Combine(root, "assets.bin"), FileMode.CreateNew);
        using var packedGrass = new FileStream(Path.Combine(root, "grass.bin"), FileMode.CreateNew);
        var blocks = new List<GrassBlock>();
        var missing = new HashSet<uint>();
        foreach (var file in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(file);
            PackGrass(map, file.NameLower, blocks, packedGrass, cells, width);
            var b = map.CMapData;
            if (map.AllEntities == null || !Overlap(cells,width,b.entitiesExtentsMin,b.entitiesExtentsMax).Any())
                continue;
            int mapId = world.maps.Count;
            world.maps.Add(new MapBox {name=file.NameLower, min=Components(b.entitiesExtentsMin),
                                      max=Components(b.entitiesExtentsMax)});
            // Expand base interiors once. Keep the parent gate for arbitrary later cameras.
            foreach (var e in Entities(map, Vector3.Zero, float.MaxValue))
            {
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                if (!types.TryGetValue(e.CEntityDef.archetypeName, out var type) ||
                    e.Scale.X <= 0 || e.Scale.Y <= 0 || e.Scale.Z <= 0) continue;
                uint key = type.Hash.Hash;
                if (missing.Contains(key)) continue;
                var (lo, hi) = Bounds.From(type).Extents(e);
                var touched = Overlap(cells,width,lo,hi).ToList();
                if (touched.Count == 0) continue;
                if (!world.assets.ContainsKey(key))
                {
                    var asset = Pack(type, output, masks);
                    if (asset == null || asset.groups.Count == 0)
                    {
                        loaded.Remove(type.Hash);
                        missing.Add(key);
                        continue;
                    }
                    world.assets.Add(key, asset);
                    // All instances of this type now share the serialized asset.
                    loaded.Remove(type.Hash);
                }
                var p = new Placement {map=mapId, entity=e.Index, interior=e.MloParent?.Index, hash=key,
                                       level=level.ToString(), transform=Transform.From(e)};
                if (e.MloParent != null)
                {
                    p.parent = Transform.From(e.MloParent);
                    p.parentBox = Bounds.From(types[e.MloParent.CEntityDef.archetypeName]);
                }
                foreach (var list in touched) list.Add(world.placements.Count);
                world.placements.Add(p);
            }
        }
        if (world.placements.Count == 0) throw new InvalidDataException("No High geometry in requested tiles");
        output.Flush();
        packedGrass.Flush();
        Save(Path.Combine(root,"grass.json"), blocks);
        Save(Path.Combine(root,"policy.json"), new {surface_policy=Policy, preview_hour=PreviewHour,
            placement_policy=PlacementPolicy, excluded_proxy_assets=Proxies, time_flags_source="embedded", format=Format});
        foreach (var ((x,y), list) in cells) Save(Path.Combine(tiles, $"{x}_{y}.json"), list);
        Save(Path.Combine(root,"world.json"), world);
        Console.WriteLine($"{world.tiles.Count} tiles, {world.placements.Count} placements, {world.assets.Count} assets");
    }

    class Reader : IDisposable
    {
        readonly World world;
        readonly string path;
        readonly Stream pack;
        readonly Dictionary<string, int[]> cells = new();
        readonly HashSet<string> textures = new();
        List<GrassBlock> grass;
        Stream packedGrass;
        public Reader(string path)
        {
            this.path = path;
            world = Read<World>(Path.Combine(path, "world.json"));
            if (world.format != Format) throw new InvalidDataException("Unknown tile version");
            pack = File.OpenRead(Path.Combine(path,"assets.bin"));
        }
        public void Dispose() { pack.Dispose(); packedGrass?.Dispose(); }

        public void ClearGeometry()
        {
            foreach (var asset in world.assets.Values)
            foreach (var part in asset.groups)
            {
                part.geometry = null;
                part.positions = null;
            }
        }

        List<object> GrassAt(double[] xyz, float radius)
        {
            var center = Center(xyz);
            var result = new List<object>();
            if (grass == null)
            {
                grass = Read<List<GrassBlock>>(Path.Combine(path,"grass.json"));
                foreach (var b in grass) { b.lower=b.Bound("min"); b.upper=b.Bound("max"); }
            }
            packedGrass ??= File.OpenRead(Path.Combine(path,"grass.bin"));
            foreach (var block in grass)
            {
                var lo=block.lower; var hi=block.upper;
                if (Vector3.Distance(center, Vector3.Clamp(center,lo,hi)) > radius) continue;
                var step=(hi-lo)/65536f;
                var data=new byte[block.length];
                packedGrass.Position=block.offset;
                packedGrass.ReadExactly(data);
                int size=0;
                for (int i=0;i<data.Length;i+=16)
                {
                    var p=new Vector3(BitConverter.ToUInt16(data,i),BitConverter.ToUInt16(data,i+2),
                                      BitConverter.ToUInt16(data,i+4));
                    if (Vector3.Distance(center, lo + step * p) > radius) continue;
                    Array.Copy(data,i,data,size,16);
                    size+=16;
                }
                if (size==0) continue;
                var row = block.meta.ToDictionary(k=>k.Key,k=>(object)k.Value);
                row.Add("instances", data.AsSpan(0,size).ToArray());
                result.Add(row);
            }
            return result;
        }

        IEnumerable<(Placement, Asset, YmapEntityDef)> Select(double[] xyz, float radius)
        {
            var center = Center(xyz);
            var ids = new SortedSet<int>();
            foreach (string cell in Cells(center, radius, world.width))
            {
                if (!world.tiles.Contains(cell)) throw new InvalidDataException($"Missing coverage at tile {cell}");
                if (!cells.TryGetValue(cell, out var values))
                    cells[cell] = values = Read<int[]>(Path.Combine(path, "tiles", cell+".json"));
                ids.UnionWith(values);
            }
            foreach (int id in ids)
            {
                var p = world.placements[id];
                var b = world.maps[p.map];
                if (Vector3.Distance(center, Vector3.Clamp(center, new Vector3(b.min), new Vector3(b.max))) > radius)
                    continue;
                if (p.parent != null && !p.parentBox.Near(p.parent.Entity(), center, radius)) continue;
                var e = p.transform.Entity();
                var asset = world.assets[p.hash];
                if (asset.box.Near(e, center, radius)) yield return (p,asset,e);
            }
        }

        public void Replay(string folder, double[] xyz, float radius)
        {
            Directory.CreateDirectory(folder);
            var groups = new List<object>();
            var masks = new HashSet<string>();
            using var vertices = new BinaryWriter(File.Create(Path.Combine(folder,"vertices.f32")));
            using var indices = new BinaryWriter(File.Create(Path.Combine(folder,"faces.i32")));
            using var raw = new BinaryWriter(File.Create(Path.Combine(folder,"source.bin")));
            foreach (var (p, asset, e) in Select(xyz, radius))
            {
                foreach (var part in asset.groups)
                {
                    var g = part.Load(pack);
                    var stream = RecordSource(raw, g, e, checked((int)(vertices.BaseStream.Position/32)), part.pose);
                    var rest = part.rest == null ? Matrix.Identity : new Matrix(part.rest);
                    var usable = Geometry(vertices, indices, e, xyz, g, rest);
                    groups.Add(new {map=world.maps[p.map].name, p.entity, p.interior, asset=asset.name, p.hash,
                        part.cloth, asset.timeFlags, p.level, lodTriangles=asset.lod, usable, stream, renderMask=part.mask,
                        triangles=part.indices/3, part.material});
                    foreach (var map in part.material.GetProperty("maps").EnumerateObject())
                    {
                        if (map.Value.ValueKind == JsonValueKind.Null) continue;
                        var name = map.Value.GetProperty("file").GetString();
                        if (name != Path.GetFileName(name)) throw new InvalidDataException("Invalid texture");
                        if (textures.Add(name))
                            File.Copy(Path.Combine(path,"textures",name),
                                      Path.Combine(folder,"..","..","textures",name));
                    }
                    foreach (string key in new[]{"alpha","height"})
                    {
                        var m = part.material.GetProperty(key);
                        if (m.ValueKind == JsonValueKind.Null) continue;
                        var name = m.GetProperty("path").GetString();
                        if (name != Path.GetFileName(name)) throw new InvalidDataException("Invalid mask");
                        if (masks.Add(name)) File.Copy(Path.Combine(path,"masks",name), Path.Combine(folder,name));
                    }
                }
            }
            if (groups.Count == 0) throw new InvalidDataException("Empty survey");
            Save(Path.Combine(folder,"scene.json"), new {capture=(string)null, center=xyz, radius,
                world.placementPolicy, fragmentPose="intact-bind-v1", counts=new {tileGroups=groups.Count},
                grassBatches=GrassAt(xyz,radius+1), groups});
        }

        // Same visible buckets, whole-triangle AABB test and compact vertex order as mesh.py.
        // Use the original local float arithmetic, subtracting the double camera centre first.
        public void Ply(string file, double[] xyz, float radius, int hour)
        {
            var vertices = new List<Vector3>();
            using var bytes = new MemoryStream();
            using var faces = new BinaryWriter(bytes);
            int group = -1;
            foreach (var (p, asset, e) in Select(xyz, radius))
            {
                var delta = new Vector3((float)(e.Position.X-xyz[0]), (float)(e.Position.Y-xyz[1]),
                                        (float)(e.Position.Z-xyz[2]));
                foreach (var part in asset.groups)
                {
                    ++group;
                    if (!Visible(asset,part,hour)) continue;
                    var src = part.Local(pack);
                    var ix = part.geometry.IndexBuffer.Indices;
                    var v = new Vector3[src.Length];
                    var remap = new int[src.Length];
                    for (int i=0; i<src.Length; ++i)
                        v[i] = Vector3.Transform(src[i] * e.Scale, e.Orientation) + delta;
                    var keep = new bool[ix.Length/3];
                    for (int j=0; j<ix.Length; j+=3)
                    {
                        var a = v[ix[j]];
                        var b = v[ix[j+1]];
                        var c = v[ix[j+2]];
                        var lo = Vector3.Min(a, Vector3.Min(b,c));
                        var hi = Vector3.Max(a, Vector3.Max(b,c));
                        // mesh.py's np.clip(0., lo, hi) promotes the float32 box to float64.
                        // A float length can round an out-of-range face back onto the radius.
                        var n = Vector3.Clamp(Vector3.Zero,lo,hi);
                        double x=n.X, y=n.Y, z=n.Z;
                        if (Math.Sqrt(x*x + y*y + z*z) > radius) continue;
                        keep[j/3] = true;
                        remap[ix[j]] = remap[ix[j+1]] = remap[ix[j+2]] = 1;
                    }
                    for (int i=0; i<v.Length; ++i)
                        if (remap[i] != 0) { remap[i] = vertices.Count; vertices.Add(v[i]); }
                    for (int j=0; j<ix.Length; j+=3)
                        if (keep[j/3])
                        {
                            faces.Write((byte)3);
                            faces.Write(remap[ix[j]]);
                            faces.Write(remap[ix[j+1]]);
                            faces.Write(remap[ix[j+2]]);
                            faces.Write(group);
                        }
                }
            }
            if (vertices.Count == 0) throw new InvalidDataException("Empty visible survey");
            string header = $"ply\nformat binary_little_endian 1.0\nelement vertex {vertices.Count}\n" +
                "property float x\nproperty float y\nproperty float z\n" +
                $"element face {bytes.Length/17}\nproperty list uchar int vertex_indices\nproperty int group_id\nend_header\n";
            using var output = new FileStream(file, FileMode.CreateNew);
            output.Write(Encoding.ASCII.GetBytes(header));
            output.Write(MemoryMarshal.AsBytes(CollectionsMarshal.AsSpan(vertices)));
            bytes.WriteTo(output);
        }
    }

    public static void RunTiles(string[] args)
    {
        if (args.Length==4 && args[0]=="upgrade")
        {
            Upgrade(args[1],args[2],args[3]);
            return;
        }
        if (args.Length != 7 && args.Length != 5 && !(args.Length==6 && args[0]=="ply"))
            throw new ArgumentException("build OUT JOBS RADIUS WIDTH GAME SHADERS | replay/ply OUT JOBS RADIUS WORLD [HOUR]");
        string folder = args[1];
        if (Directory.Exists(folder) || File.Exists(folder)) throw new IOException("Choose a new output directory");
        var jobs = Read<Dictionary<string,double[]>>(args[2]);
        if (jobs.Count == 0 || jobs.Keys.Any(k => k.Length != 32 || k.Any(c => !"0123456789abcdef".Contains(c))))
            throw new ArgumentException("Expected a nonempty set of scene IDs");
        float radius = float.Parse(args[3], CultureInfo.InvariantCulture);
        if (args[0] == "build" && args.Length == 7)
        {
            var extractor = new Extract(args[5],args[6],folder,true,true,true,new HashSet<string>());
            extractor.Tile(jobs.Values, int.Parse(args[4]), radius);
        }
        else if ((args[0] == "replay" || args[0] == "ply") && args.Length <= 6)
        {
            int hour=args.Length==6 ? int.Parse(args[5]) : PreviewHour;
            if (hour<0 || hour>23) throw new ArgumentOutOfRangeException("hour");
            using var reader = new Reader(args[4]);
            bool rich = args[0] == "replay";
            Directory.CreateDirectory(rich ? Path.Combine(folder,"textures") : folder);
            int processed = 0;
            foreach (var pair in jobs)
            {
                if (rich) reader.Replay(Path.Combine(folder,"scenes",pair.Key),pair.Value,radius);
                else reader.Ply(Path.Combine(folder,pair.Key+".ply"),pair.Value,radius,hour);
                if (++processed % 64 == 0) reader.ClearGeometry();
            }
        }
        else throw new ArgumentException("Unknown tile operation");
    }
}

class TileTool
{
    static void Main(string[] args) => Extract.RunTiles(args);
}
