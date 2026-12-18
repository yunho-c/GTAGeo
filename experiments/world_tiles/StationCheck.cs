// SPDX-License-Identifier: GPL-3.0-or-later
// Compile with Extract.cs alone. No tile index, serialized assets or tile transforms are used.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using CodeWalker.GameFiles;
using SharpDX;
using Lod = CodeWalker.GameFiles.rage__eLodType;

partial class Extract
{
    readonly struct Hit
    {
        public readonly uint hash;
        readonly Vector3 position, scale;
        readonly Quaternion rotation;
        public Hit(YmapEntityDef e, Archetype type)
        {
            hash = type.Hash.Hash;
            position = e.Position;
            scale = e.Scale;
            rotation = e.Orientation;
        }
        public YmapEntityDef Entity() => new YmapEntityDef {
            Position = position, Scale = scale, Orientation = rotation
        };
    }

    // Read each original YMAP once, testing every supplied centre against its
    // unmodified bounds. Run the direct extractor's interior gate per centre.
    Dictionary<string,List<Hit>> FindStations(Dictionary<string,double[]> jobs, float radius)
    {
        var centers = jobs.ToDictionary(p => p.Key, p => new Vector3((float)p.Value[0],
                                                (float)p.Value[1], (float)p.Value[2]));
        var hits = jobs.Keys.ToDictionary(k => k, k => new List<Hit>());
        foreach (var file in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(file);
            if (map.AllEntities == null) continue;
            var b = map.CMapData;
            foreach (var (key, center) in centers)
            {
                var near = Vector3.Clamp(center, b.entitiesExtentsMin, b.entitiesExtentsMax);
                if (Vector3.Distance(center, near) > radius) continue;
                var selected = hits[key];
                foreach (var e in Entities(map, center, radius))
                {
                    var level = e.CEntityDef.lodLevel;
                    if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                    if (!types.TryGetValue(e.CEntityDef.archetypeName, out var type)) continue;
                    if (e.Scale.X <= 0 || e.Scale.Y <= 0 || e.Scale.Z <= 0) continue;
                    var local = Vector3.Transform(center - e.Position, Quaternion.Invert(e.Orientation));
                    var nearest = Vector3.Clamp(local, type.BBMin * e.Scale, type.BBMax * e.Scale);
                    if (Vector3.Distance(local, nearest) <= radius) selected.Add(new Hit(e, type));
                }
            }
        }
        return hits;
    }

    // Keep exactly the fields used by static_geometry.mesh.read_geometry.
    // The independent full-survey probes also check material maps and raw streams.
    void WriteStation(string folder, List<Hit> hits, double[] xyz, float radius)
    {
        using var vertices = new BinaryWriter(File.Create(Path.Combine(folder,"vertices.f32")));
        using var indices = new BinaryWriter(File.Create(Path.Combine(folder,"faces.i32")));
        var groups = new List<object>();
        int supplemental = 0;
        foreach (var hit in hits)
        {
            var e = hit.Entity();
            var type = types[hit.hash];
            var models = Drawables(type, out var source);
            uint? timeFlags = type is TimeArchetype timed ? timed.TimeFlags : null;
            int start = groups.Count;
            foreach (var (model, cloth) in models)
            foreach (var part in model.DrawableModels?.High ?? Array.Empty<DrawableModel>())
            {
                if (!RestPose(model, part, out var rest, out _)) continue;
                foreach (var g in part.Geometries)
                {
                    if (g.Shader == null || g.VertexData == null) continue;
                    Geometry(vertices, indices, e, xyz, g, rest);
                    var name = shaders.GetValueOrDefault(g.Shader.FileName, $"0x{g.Shader.FileName.Hash:x8}");
                    groups.Add(new {asset=source.NameLower, cloth, timeFlags, renderMask=part.RenderMask,
                                    triangles=g.IndexBuffer.Indices.Length/3,
                                    material=new {name, bucket=g.Shader.RenderBucket}});
                }
            }
            if (groups.Count > start && supplementalTypes.Contains(hit.hash)) supplemental++;
        }
        if (groups.Count == 0) throw new InvalidDataException("Empty direct survey");
        using var metadata = File.Create(Path.Combine(folder,"scene.json"));
        JsonSerializer.Serialize(metadata, new {center=xyz, radius, supplemental, groups});
    }

    public static void CheckStations(string[] args)
    {
        if (args.Length != 5) throw new ArgumentException("GAME SHADERS JOBS RADIUS SCRATCH");
        var jobs = JsonSerializer.Deserialize<Dictionary<string,double[]>>(File.ReadAllText(args[2]));
        float radius = float.Parse(args[3], CultureInfo.InvariantCulture);
        var reader = new Extract(args[0],args[1],args[4],true,true,true,new HashSet<string>());
        var hits = reader.FindStations(jobs, radius);
        Console.WriteLine("ready");
        // Keep a bounded drawable cache. The caller owns the temporary directory
        // and initiates each write only after hashing the previous station.
        while (Console.ReadLine() is string key)
        {
            if (GC.GetTotalMemory(false) > 580L*1024*1024)
            {
                reader.loaded.Clear();
                GC.Collect();
            }
            reader.WriteStation(args[4], hits[key], jobs[key], radius);
            Console.WriteLine(key);
        }
    }
}

class StationCheck
{
    static void Main(string[] args) => Extract.CheckStations(args);
}
