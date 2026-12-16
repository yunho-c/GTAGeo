// SPDX-License-Identifier: GPL-3.0-or-later
// Read-only, base-game Legacy exterior survey. No game process or Blender required.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Xml.Linq;
using CodeWalker.GameFiles;
using CodeWalker.Utils;
using SharpDX;
using Lod = CodeWalker.GameFiles.rage__eLodType;

class Extract
{
    static IEnumerable<RpfEntry> Entries(RpfFile file)
    {
        foreach (var e in file.AllEntries.OfType<RpfFileEntry>()) yield return e;
        foreach (var child in file.Children)
            foreach (var e in Entries(child)) yield return e;
    }

    static IEnumerable<RpfEntry> Archives(string game)
    {
        GTA5Keys.LoadFromPath(game);
        for (char id = 'f'; id <= 'u'; id++)
        {
            var name = $"x64{id}.rpf";
            var file = new RpfFile(Path.Combine(game, name), name);
            file.ScanStructure(_ => { }, error => throw new InvalidDataException(error));
            foreach (var e in Entries(file)) yield return e;
        }
    }

    readonly Dictionary<uint, Archetype> types = new();
    readonly Dictionary<uint, RpfEntry> models = new(), dictionaries = new(), textures = new();
    readonly Dictionary<uint, string> shaders;
    readonly List<RpfEntry> maps = new();
    readonly Dictionary<uint, Drawable> loaded = new();

    Extract(string game, string xml)
    {
        shaders = XDocument.Load(xml).Descendants("FileName").Elements("Item")
            .Select(x => x.Value).Distinct().ToDictionary(s => JenkHash.GenHash(s.ToLowerInvariant()));
        foreach (var e in Archives(game))
        {
            uint Key() => JenkHash.GenHash(e.GetShortNameLower());
            switch (Path.GetExtension(e.NameLower))
            {
                case ".ymap": maps.Add(e); break;
                case ".ydr": models.TryAdd(Key(), e); break;
                case ".ydd": dictionaries.TryAdd(Key(), e); break;
                case ".ytd": textures.TryAdd(Key(), e); break;
                case ".ytyp":
                    var file = RpfFile.GetFile<YtypFile>(e);
                    foreach (var t in file.AllArchetypes ?? Array.Empty<Archetype>()) types[t.Hash] = t;
                    break;
            }
        }
    }

    Drawable Model(Archetype type, out RpfEntry source)
    {
        var hash = type.BaseArchetypeDef.assetName.Hash;
        bool inDict = dictionaries.TryGetValue(type.DrawableDict, out source);
        if (!inDict && !models.TryGetValue(hash, out source)) return null;
        if (!loaded.TryGetValue(type.Hash, out var model))
        {
            model = inDict ? RpfFile.GetFile<YddFile>(source).Dict.GetValueOrDefault(hash)
                           : RpfFile.GetFile<YdrFile>(source).Drawable;
            loaded[type.Hash] = model;
        }
        return model;
    }

    // Resolve named textures only. Never guess a terrain layer or a parent dictionary.
    readonly Dictionary<string, object> channels = new();
    object Channel(string folder, TextureBase sampler, Drawable model, Archetype type, bool alpha)
    {
        uint key = JenkHash.GenHash(sampler.Name.ToLowerInvariant());
        string id = $"{type.Hash.Hash:x8}-{key:x8}" + (alpha ? "-alpha" : "");
        if (channels.TryGetValue(id, out var known)) return known;
        var texture = sampler as Texture ?? model.ShaderGroup.TextureDictionary?.Lookup(key);
        string source = "embedded";
        if (texture?.Data == null && textures.TryGetValue(type.TextureDict, out var entry))
        {
            texture = RpfFile.GetFile<YtdFile>(entry).TextureDict?.Lookup(key);
            source = entry.Path;
        }
        if (texture?.Data == null) return channels[id] = null;
        var pixels = DDSIO.GetPixels(texture, 0);
        int count = texture.Width * texture.Height;
        if (pixels?.Length != 4 * count) return channels[id] = null;
        var gray = new byte[count];
        // Allow small RGB differences from DXT's 5:6:5 endpoints. Reject colored data.
        for (int i = 0; i < count; i++)
        {
            int j = 4 * i;
            if (alpha) { gray[i] = pixels[j+3]; continue; }
            if (Math.Abs(pixels[j] - pixels[j+1]) > 16 || Math.Abs(pixels[j+2] - pixels[j+1]) > 16)
                return channels[id] = null;
            gray[i] = pixels[j+1];
        }
        if (alpha && (gray.Min() >= 128 || gray.Max() < 128)) return channels[id] = null;
        string path = id + ".u8";
        File.WriteAllBytes(Path.Combine(folder, path), gray);
        return channels[id] = new { path, source, width = texture.Width, height = texture.Height,
                                   format = texture.Format.ToString(), min = gray.Min(), max = gray.Max() };
    }

    object Material(string folder, ShaderFX shader, Drawable model, Archetype type)
    {
        var name = shaders.GetValueOrDefault(shader.FileName, $"0x{shader.FileName.Hash:x8}");
        var samplers = new Dictionary<string, string>();
        var parameters = new Dictionary<string, float>();
        var block = shader.ParametersList;
        object height = null, alpha = null;
        for (int i = 0; i < block.Parameters.Length; i++)
        {
            var key = (ShaderParamNames)block.Hashes[i];
            var data = block.Parameters[i].Data;
            if (data is TextureBase tex && !string.IsNullOrEmpty(tex.Name))
            {
                samplers[key.ToString()] = tex.Name;
                if (key == ShaderParamNames.heightSampler && shader.RenderBucket == 0)
                    height = Channel(folder, tex, model, type, false);
                if (key == ShaderParamNames.DiffuseSampler && shader.RenderBucket == 3 &&
                    (name.Contains("cutout") || name.StartsWith("trees_") && !name.Contains("shadow")))
                    alpha = Channel(folder, tex, model, type, true);
            }
            if (data is Vector4 v && (key.ToString().StartsWith("height") ||
                key == ShaderParamNames.useTessellation || key == ShaderParamNames.bumpiness))
                parameters[key.ToString()] = v.X;
        }
        return new { name, bucket = shader.RenderBucket, samplers, parameters, height, alpha };
    }

    static void WriteVector(BinaryWriter writer, Vector3 v)
    {
        writer.Write(v.X); writer.Write(v.Y); writer.Write(v.Z);
    }

    // Vertices are local to ground_center, in the same world axes, to preserve millimetres.
    static bool Geometry(BinaryWriter vertices, BinaryWriter indices, YmapEntityDef entity,
                         Vector3 center, DrawableGeometry geometry)
    {
        var data = geometry.VertexData;
        var ix = geometry.IndexBuffer.Indices;
        if (ix.Length % 3 != 0 || ix.Any(i => i >= data.VertexCount))
            throw new InvalidDataException("Invalid triangle indices");
        int start = checked((int)(vertices.BaseStream.Position / 32));
        const int uv = (int)VertexSemantics.TexCoord0, normal = (int)VertexSemantics.Normal;
        bool hasUV = (data.Info.Flags & (1 << uv)) != 0 && data.Info.GetComponentType(uv) == VertexComponentType.Float2;
        bool hasNormal = (data.Info.Flags & (1 << normal)) != 0 && data.Info.GetComponentType(normal) == VertexComponentType.Float3;
        bool usable = hasUV && hasNormal;
        for (int i = 0; i < data.VertexCount; i++)
        {
            var p = data.GetVector3(i, (int)VertexSemantics.Position);
            var n = hasNormal ? data.GetVector3(i, normal) : Vector3.Zero;
            var t = hasUV ? data.GetVector2(i, uv) : Vector2.Zero;
            if (!float.IsFinite(t.X) || !float.IsFinite(t.Y)) { usable = false; t = Vector2.Zero; }
            if (n.LengthSquared() < 0.01f) usable = false;
            WriteVector(vertices, Vector3.Transform(p * entity.Scale, entity.Orientation) + (entity.Position - center));
            WriteVector(vertices, Vector3.Normalize(Vector3.Transform(n / entity.Scale, entity.Orientation)));
            vertices.Write(t.X); vertices.Write(t.Y);
        }
        foreach (ushort i in ix) indices.Write(start + i);
        return usable;
    }

    static int Triangles(DrawableModel[] models)
    {
        int count = 0;
        foreach (var model in models ?? Array.Empty<DrawableModel>())
            foreach (var g in model.Geometries) count += g.IndexBuffer.Indices.Length / 3;
        return count;
    }

    void Survey(string folder, float radius, string capture)
    {
        using var record = JsonDocument.Parse(File.ReadAllText(Path.Combine(capture, "capture.json")));
        var xyz = record.RootElement.GetProperty("ground_center").EnumerateArray().Select(v => v.GetSingle()).ToArray();
        var center = new Vector3(xyz[0], xyz[1], xyz[2]);
        if (Directory.Exists(folder)) throw new IOException("Choose a fresh output folder: " + folder);
        Directory.CreateDirectory(folder);
        channels.Clear();
        var groups = new List<object>();
        var counts = new Dictionary<string, int>();
        void Count(string key) => counts[key] = counts.GetValueOrDefault(key) + 1;
        using var vertices = new BinaryWriter(File.Create(Path.Combine(folder, "vertices.f32")));
        using var indices = new BinaryWriter(File.Create(Path.Combine(folder, "faces.i32")));
        foreach (var file in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(file);
            var bounds = map.CMapData;
            if (map.AllEntities == null || Vector3.Distance(center, Vector3.Clamp(center,
                    bounds.entitiesExtentsMin, bounds.entitiesExtentsMax)) > radius) continue;
            foreach (var e in map.AllEntities)
            {
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                if (!types.TryGetValue(e.CEntityDef.archetypeName, out var type))
                {
                    if (Vector3.Distance(center, e.Position) <= radius) Count("unknown_archetype_near_origin");
                    continue;
                }
                if (e.Scale.X <= 0 || e.Scale.Y <= 0 || e.Scale.Z <= 0) { Count("invalid_scale"); continue; }
                var local = Vector3.Transform(center - e.Position, Quaternion.Invert(e.Orientation));
                var nearest = Vector3.Clamp(local, type.BBMin * e.Scale, type.BBMax * e.Scale);
                if (Vector3.Distance(local, nearest) > radius) continue;
                var model = Model(type, out var source);
                if (model == null) { Count("unresolved_" + type.BaseArchetypeDef.assetType); continue; }
                var lods = model.DrawableModels;
                if (lods?.High == null) { Count("no_high"); continue; }
                Count(level.ToString());
                var lodTriangles = new[] { Triangles(lods.High), Triangles(lods.Med),
                                           Triangles(lods.Low), Triangles(lods.VLow) };
                foreach (var part in lods.High)
                {
                    if (part.HasSkin != 0 || part.BoneIndex != 0) { Count("skipped_rigged_part"); continue; }
                    foreach (var g in part.Geometries)
                    {
                        if (g.Shader == null || g.VertexData == null) { Count("missing_geometry_data"); continue; }
                        var usable = Geometry(vertices, indices, e, center, g);
                        groups.Add(new { map = file.NameLower, entity = e.Index, asset = source.NameLower,
                            hash = type.Hash.Hash, level = level.ToString(), lodTriangles, usable,
                            triangles = g.IndexBuffer.Indices.Length / 3, material = Material(folder, g.Shader, model, type) });
                    }
                }
            }
        }
        if (groups.Count == 0) throw new InvalidDataException("No static High geometry in the selected region.");
        var scene = new { capture = Path.GetFullPath(capture), center = xyz, radius, counts, groups };
        File.WriteAllText(Path.Combine(folder, "scene.json"), JsonSerializer.Serialize(scene));
        Console.WriteLine($"{folder}  {groups.Count} groups  {indices.BaseStream.Position / 12} triangles");
    }

    static void Main(string[] args)
    {
        if (args.Length < 5) throw new ArgumentException("game_dir Shaders.xml output_dir radius_m capture_dir [...]");
        float radius = float.Parse(args[3], CultureInfo.InvariantCulture);
        if (!float.IsFinite(radius) || radius <= 0) throw new ArgumentOutOfRangeException("radius_m");
        var reader = new Extract(args[0], args[1]);
        foreach (var capture in args.Skip(4))
        {
            var dir = new DirectoryInfo(capture);
            reader.Survey(Path.Combine(args[2], dir.Parent.Name, dir.Name), radius, dir.FullName);
        }
    }
}
