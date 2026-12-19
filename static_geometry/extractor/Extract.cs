// SPDX-License-Identifier: GPL-3.0-or-later
// Read-only Legacy static geometry for GTAGeo. No game process or Blender required.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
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

    static IEnumerable<(RpfEntry Entry, bool Supplemental)> Archives(string game, bool rich)
    {
        GTA5Keys.LoadFromPath(game);
        if (rich)
        {
            var common = new RpfFile(Path.Combine(game, "x64a.rpf"), "x64a.rpf");
            common.ScanStructure(_ => { }, error => throw new InvalidDataException(error));
            foreach (var e in Entries(common).Where(e => e.NameLower == "mapdetail.ytd")) yield return (e, false);
        }
        // Index the shared prop library last. Its maps include the prologue and
        // must not add a second set of placements to the existing world.
        foreach (char id in "fghijklmnopqrstuc")
        {
            var name = $"x64{id}.rpf";
            var file = new RpfFile(Path.Combine(game, name), name);
            file.ScanStructure(_ => { }, error => throw new InvalidDataException(error));
            foreach (var e in Entries(file)) yield return (e, id == 'c');
        }
    }

    readonly Dictionary<uint, Archetype> types = new();
    readonly Dictionary<uint, RpfEntry> models = new(), dictionaries = new(), textures = new();
    readonly Dictionary<uint, string> shaders;
    readonly List<RpfEntry> maps = new();
    readonly Dictionary<RpfEntry, (Vector3 min, Vector3 max)> mapBounds = new();
    readonly Dictionary<uint, RpfEntry> fragments = new();
    readonly Dictionary<uint, uint> parents = new();
    readonly Dictionary<uint, List<uint>> highTextures = new();
    readonly Dictionary<uint, (DrawableBase Model, bool Cloth)[]> loaded = new();
    readonly HashSet<uint> supplementalTypes = new();
    readonly Dictionary<uint, CCompositeEntityType> composites = new();
    readonly bool rich;
    readonly bool interiors;
    readonly string root;
    readonly HashSet<string> references;

    static void IndexTypes(RpfEntry entry, bool supplemental, Dictionary<uint, Archetype> table,
                           HashSet<uint> added = null, Dictionary<uint, CCompositeEntityType> composites = null)
    {
        var file = RpfFile.GetFile<YtypFile>(entry);
        foreach (var type in file.AllArchetypes ?? Array.Empty<Archetype>())
        {
            if (!supplemental) table[type.Hash] = type;
            else if (table.TryAdd(type.Hash, type)) added?.Add(type.Hash);
        }
        if (supplemental || composites == null) return;
        foreach (var c in file.CompositeEntityTypes ?? Array.Empty<CCompositeEntityType>())
            composites[JenkHash.GenHash(c.Name.ToString().ToLowerInvariant())] = c;
    }

    // Resolve the authored intact model after indexing all libraries. Keep the
    // placement hash for group IDs and use the start model's bounds and textures.
    // Map-based composites already have independent world-space YMAP placements.
    void ResolveCompositeModels()
    {
        foreach (var (key, c) in composites)
        {
            var name = c.StartModel.ToString().ToLowerInvariant();
            if (types.ContainsKey(key) || name.Length == 0 || c.StartImapFile.Hash != 0) continue;
            uint start = JenkHash.GenHash(name);
            if (!types.TryGetValue(start, out var model) || model.GetType() != typeof(Archetype)) continue;
            var def = model.BaseArchetypeDef;
            if (def.assetName.Hash != start || !models.TryGetValue(start, out var source) ||
                source.GetShortNameLower() != name) continue;
            def.name = key;
            var alias = new Archetype();
            alias.Init(model.Ytyp, ref def);
            // CodeWalker initializes Hash from the asset name when present.
            alias.Hash = key;
            types.Add(key, alias);
        }
    }

    Extract(string game, string xml, string root, bool rich, bool includeFragments, bool interiors,
            HashSet<string> references)
    {
        this.rich = rich;
        this.interiors = interiors;
        this.root = root;
        this.references = references;
        shaders = XDocument.Load(xml).Descendants("FileName").Elements("Item")
            .Select(x => x.Value).Distinct().ToDictionary(s => JenkHash.GenHash(s.ToLowerInvariant()));
        foreach (var shader in shaders.Values)
        {
            JenkIndex.Ensure(shader.ToLowerInvariant());
            JenkIndex.Ensure(Path.GetFileNameWithoutExtension(shader).ToLowerInvariant());
        }
        foreach (var (e, supplemental) in Archives(game, rich))
        {
            uint Key() => JenkHash.GenHash(e.GetShortNameLower());
            switch (Path.GetExtension(e.NameLower))
            {
                case ".ymap" when !supplemental: maps.Add(e); break;
                case ".ydr":
                    if (!supplemental || !fragments.ContainsKey(Key())) models.TryAdd(Key(), e);
                    break;
                case ".yft" when includeFragments: fragments.TryAdd(Key(), e); break;
                case ".ydd": dictionaries.TryAdd(Key(), e); break;
                case ".ytd": textures.TryAdd(Key(), e); break;
                case ".ymt" when rich && !supplemental && e.NameLower == "gtxd.ymt":
                    foreach (var link in RpfFile.GetFile<GtxdFile>(e).TxdRelationships)
                        parents[JenkHash.GenHash(link.Key.ToLowerInvariant())] =
                            JenkHash.GenHash(link.Value.ToLowerInvariant());
                    break;
                case ".ymf" when rich && e.NameLower == "_manifest.ymf":
                    var manifest = RpfFile.GetFile<YmfFile>(e);
                    foreach (var link in manifest.HDTxdAssetBindings ?? Array.Empty<CHDTxdAssetBinding>())
                    {
                        uint key = JenkHash.GenHash(link.targetAsset.ToString().ToLowerInvariant());
                        if (!highTextures.TryGetValue(key, out var list)) highTextures[key] = list = new();
                        list.Add(JenkHash.GenHash(link.HDTxd.ToString().ToLowerInvariant()));
                    }
                    break;
                case ".ytyp":
                    IndexTypes(e, supplemental, types, supplementalTypes, composites);
                    break;
            }
        }
        ResolveCompositeModels();
    }

    (DrawableBase Model, bool Cloth)[] Drawables(Archetype type, out RpfEntry source)
    {
        var hash = type.BaseArchetypeDef.assetName.Hash;
        bool inDict = dictionaries.TryGetValue(type.DrawableDict, out source);
        if (!inDict && !models.TryGetValue(hash, out source) && !fragments.TryGetValue(hash, out source))
            return Array.Empty<(DrawableBase, bool)>();
        if (loaded.TryGetValue(type.Hash, out var cached)) return cached;

        var parts = new List<(DrawableBase Model, bool Cloth)>();
        void Add(DrawableBase model, bool cloth = false)
        {
            if (model != null && !parts.Any(p => ReferenceEquals(p.Model, model)))
                parts.Add((model, cloth));
        }
        if (inDict) Add(RpfFile.GetFile<YddFile>(source).Dict.GetValueOrDefault(hash));
        else if (source.NameLower.EndsWith(".yft"))
        {
            var fragment = RpfFile.GetFile<YftFile>(source).Fragment;
            Add(fragment?.Drawable);
            // DrawableCloth commonly aliases the first environment cloth.
            // Keep one bind surface per drawable, without physics or damaged copies.
            Add(fragment?.DrawableCloth, true);
            foreach (var cloth in fragment?.Cloths?.data_items ?? Array.Empty<EnvironmentCloth>())
                Add(cloth?.Drawable, true);
        }
        else
        {
            var ydr = RpfFile.GetFile<YdrFile>(source);
            Add(ydr.Drawable);
            if (references.Remove(source.NameLower))
            {
                var path = Path.Combine(root, "reference");
                Directory.CreateDirectory(path);
                File.WriteAllText(Path.Combine(path, source.NameLower + ".xml"), YdrXml.GetXml(ydr, path));
            }
        }
        return loaded[type.Hash] = parts.ToArray();
    }

    // Only follow named dependencies. Never search unrelated dictionaries for similar names.
    readonly Dictionary<string, object> channels = new();
    readonly Dictionary<uint, TextureDictionary> textureCache = new();
    readonly Dictionary<string, object> images = new();
    IEnumerable<uint> Dependencies(Archetype type, bool detail)
    {
        uint key = type.TextureDict;
        var seen = new HashSet<uint>();
        if (highTextures.TryGetValue(type.BaseArchetypeDef.assetName, out var bindings))
            foreach (var hd in bindings) yield return hd;
        while (key != 0 && seen.Add(key))
        {
            if (highTextures.TryGetValue(key, out var levels))
                foreach (var hd in levels) yield return hd;
            yield return key;
            if (!parents.TryGetValue(key, out key)) break;
        }
        if (detail) yield return JenkHash.GenHash("mapdetail");
    }

    Texture Resolve(TextureBase sampler, DrawableBase model, Archetype type, out string source)
    {
        uint key = JenkHash.GenHash(sampler.Name.ToLowerInvariant());
        var texture = sampler as Texture ?? model.ShaderGroup.TextureDictionary?.Lookup(key);
        source = "embedded";
        bool detail = rich && sampler.Name.StartsWith("env_", StringComparison.OrdinalIgnoreCase);
        foreach (var dep in Dependencies(type, detail).Distinct())
        {
            if (!textures.TryGetValue(dep, out var entry)) continue;
            if (!textureCache.TryGetValue(dep, out var dict))
            {
                if (textureCache.Count >= 32) textureCache.Clear();
                textureCache[dep] = dict = RpfFile.GetFile<YtdFile>(entry).TextureDict;
            }
            var candidate = dict?.Lookup(key);
            if (candidate?.Data == null || (texture?.Data != null &&
                candidate.Width * candidate.Height <= texture.Width * texture.Height)) continue;
            texture = candidate;
            source = entry.Path;
        }
        return texture?.Data == null ? null : texture;
    }

    object Image(TextureBase sampler, DrawableBase model, Archetype type)
    {
        string key = $"{type.Hash.Hash:x8}-{sampler.Name.ToLowerInvariant()}";
        if (images.TryGetValue(key, out var known)) return known;
        var texture = Resolve(sampler, model, type, out var source);
        if (texture == null) return images[key] = null;
        var bytes = DDSIO.GetDDSFile(texture);
        string file = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant() + ".dds";
        var path = Path.Combine(root, "textures", file);
        if (!File.Exists(path)) File.WriteAllBytes(path, bytes);
        return images[key] = new { file, source, width = texture.Width, height = texture.Height,
                                  format = texture.Format.ToString(), levels = texture.Levels };
    }

    object Channel(string folder, TextureBase sampler, DrawableBase model, Archetype type, bool alpha)
    {
        uint key = JenkHash.GenHash(sampler.Name.ToLowerInvariant());
        string id = $"{type.Hash.Hash:x8}-{key:x8}" + (alpha ? "-alpha" : "");
        if (channels.TryGetValue(id, out var known)) return known;
        var texture = Resolve(sampler, model, type, out string source);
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

    static float[] Components(Vector4 v) => new[] { v.X, v.Y, v.Z, v.W };
    static float[] Components(Vector3 v) => new[] { v.X, v.Y, v.Z };

    object Material(string folder, ShaderFX shader, DrawableBase model, Archetype type)
    {
        var name = shaders.GetValueOrDefault(shader.FileName, $"0x{shader.FileName.Hash:x8}");
        var samplers = new Dictionary<string, string>();
        var parameters = new Dictionary<string, float>();
        var vectors = new Dictionary<string, object>();
        var maps = new Dictionary<string, object>();
        var block = shader.ParametersList;
        object height = null, alpha = null;
        for (int i = 0; i < block.Parameters.Length; i++)
        {
            var key = (ShaderParamNames)block.Hashes[i];
            var data = block.Parameters[i].Data;
            if (data is TextureBase tex && !string.IsNullOrEmpty(tex.Name))
            {
                samplers[key.ToString()] = tex.Name;
                if (rich) maps[key.ToString()] = Image(tex, model, type);
                if (key == ShaderParamNames.heightSampler && shader.RenderBucket == 0)
                    height = Channel(folder, tex, model, type, false);
                if (key == ShaderParamNames.DiffuseSampler && shader.RenderBucket == 3 &&
                    (name.Contains("cutout") || name.StartsWith("trees_") && !name.Contains("shadow")))
                    alpha = Channel(folder, tex, model, type, true);
            }
            if (rich && data is Vector4 vec) vectors[key.ToString()] = Components(vec);
            if (rich && data is Vector4[] array) vectors[key.ToString()] = array.Select(Components).ToArray();
            if (data is Vector4 v && (key.ToString().StartsWith("height") ||
                key == ShaderParamNames.useTessellation || key == ShaderParamNames.bumpiness))
                parameters[key.ToString()] = v.X;
        }
        return new { name, bucket = shader.RenderBucket, samplers, parameters, height, alpha, vectors, maps };
    }

    // Standalone skinned props use byte weights and a per-geometry bone palette.
    // Mixed rigid/animated models need a separate pose decision.
    static bool ValidPropSkin(DrawableGeometry g)
    {
        var v = g.VertexData;
        const int weights = (int)VertexSemantics.BlendWeights, indices = (int)VertexSemantics.BlendIndices;
        const int mask = (1 << weights) | (1 << indices);
        if (g.BoneIds == null || g.BoneIds.Length == 0 || v?.VertexBytes == null ||
            (v.Info.Flags & mask) != mask || v.Info.GetComponentType(weights) != VertexComponentType.Colour ||
            v.Info.GetComponentType(indices) != VertexComponentType.Colour ||
            v.VertexStride != v.Info.Stride || (long)v.VertexStride * v.VertexCount > v.VertexBytes.Length)
            return false;
        int w = v.Info.GetComponentOffset(weights), b = v.Info.GetComponentOffset(indices);
        if (w < 0 || b < 0 || Math.Max(w,b) + 4 > v.VertexStride) return false;
        for (int i = 0; i < v.VertexCount; i++, w += v.VertexStride, b += v.VertexStride)
        {
            int total = 0;
            for (int j = 0; j < 4; j++)
            {
                int weight = v.VertexBytes[w+j];
                if (weight != 0 && v.VertexBytes[b+j] >= g.BoneIds.Length) return false;
                total += weight;
            }
            if (total != 255) return false;
        }
        return true;
    }

    // Only the intact drawable belongs here. Physics children and damage variants
    // can contain copies of the same triangles in a different coordinate frame.
    static bool RestPose(DrawableBase model, DrawableModel part, out Matrix rest, out object pose)
    {
        rest = Matrix.Identity;
        pose = null;
        if (part.HasSkin == 0 && part.BoneIndex == 0) return true;
        if (model is not FragDrawable && (model is not Drawable || part.HasSkin == 0 ||
            model.DrawableModels.High.Any(p => p.HasSkin == 0) || !part.Geometries.All(ValidPropSkin)))
            return false;
        var bones = model.Skeleton?.Bones?.Items;
        if (bones == null || bones.Length == 0) return false;
        if (part.HasSkin != 0)
        {
            // Skin vertices are already in drawable bind space. At rest every
            // inverse-bind * absolute bone matrix must reduce to identity.
            foreach (var bone in bones)
            {
                var residual = (bone.BindTransformInv * bone.AbsTransform - Matrix.Identity).ToArray();
                if (residual.Any(x => !float.IsFinite(x) || Math.Abs(x) > .001f)) return false;
            }
            if (part.Geometries.Any(g => g.BoneIds?.Any(i => i >= bones.Length) == true)) return false;
            pose = new { kind = "skin_bind" };
            return true;
        }
        // CodeWalker accumulates the parent chain in AbsTransform. A rigid
        // part's vertices are relative to its bone, before entity scaling.
        if (part.BoneIndex >= bones.Length) return false;
        var b = bones[part.BoneIndex];
        rest = b.AbsTransform;
        if (b.Index != part.BoneIndex || rest.ToArray().Any(x => !float.IsFinite(x))
                || !(rest.Determinant() > 1e-8f)) return false;
        pose = new { kind = "rigid", bone = b.Name, index = b.Index, parent = b.ParentIndex,
                     // Row-vector convention, translation in the last row.
                     matrix = rest.ToArray() };
        return true;
    }

    // Keep original local-space vertex values, even for channels the depth pass ignores.
    static object RecordSource(BinaryWriter raw, DrawableGeometry g, YmapEntityDef e, int firstVertex, object pose)
    {
        var v = g.VertexData;
        int bytes = checked(v.VertexCount * v.VertexStride);
        if (v.VertexStride != v.Info.Stride || v.VertexBytes.Length < bytes)
            throw new InvalidDataException("Vertex declaration does not match buffer");
        var layout = new Dictionary<string, object>();
        for (int j = 0; j < 16; j++)
            if ((v.Info.Flags & (1 << j)) != 0)
                layout[((VertexSemantics)j).ToString()] = new {
                    offset = v.Info.GetComponentOffset(j), type = v.Info.GetComponentType(j).ToString() };
        long offset = raw.BaseStream.Position;
        raw.Write(v.VertexBytes, 0, bytes);
        var q = e.Orientation;
        return new { offset, stride = v.VertexStride, count = v.VertexCount, firstVertex, layout,
                     position = Components(e.Position), scale = Components(e.Scale), pose, boneIds = g.BoneIds,
                     rotation = new[] { q.X, q.Y, q.Z, q.W }, shader = g.ShaderID };
    }

    static void WriteVector(BinaryWriter writer, Vector3 v)
    {
        writer.Write(v.X); writer.Write(v.Y); writer.Write(v.Z);
    }

    // Vertices are local to ground_center, in the same world axes, to preserve millimetres.
    static bool Geometry(BinaryWriter vertices, BinaryWriter indices, YmapEntityDef entity,
                         double[] center, DrawableGeometry geometry, Matrix rest)
    {
        var data = geometry.VertexData;
        var ix = geometry.IndexBuffer.Indices;
        if (ix.Length % 3 != 0 || ix.Any(i => i >= data.VertexCount))
            throw new InvalidDataException("Invalid triangle indices");
        int start = checked((int)(vertices.BaseStream.Position / 32));
        const int uv = (int)VertexSemantics.TexCoord0, normal = (int)VertexSemantics.Normal;
        var uvType = data.Info.GetComponentType(uv);
        var normalType = data.Info.GetComponentType(normal);
        bool hasUV = (data.Info.Flags & (1 << uv)) != 0 &&
            (uvType == VertexComponentType.Float2 || uvType == VertexComponentType.Half2);
        bool hasNormal = (data.Info.Flags & (1 << normal)) != 0 &&
            (normalType == VertexComponentType.Float3 || normalType == VertexComponentType.RGBA8SNorm);
        var delta = new Vector3((float)(entity.Position.X - center[0]), (float)(entity.Position.Y - center[1]),
                                (float)(entity.Position.Z - center[2]));
        bool usable = hasUV && hasNormal;
        bool rigid = !rest.IsIdentity;
        var normalMatrix = rigid ? Matrix.Transpose(Matrix.Invert(rest)) : Matrix.Identity;
        for (int i = 0; i < data.VertexCount; i++)
        {
            var p = data.GetVector3(i, (int)VertexSemantics.Position);
            var n = !hasNormal ? Vector3.Zero : normalType == VertexComponentType.RGBA8SNorm ?
                (Vector3)data.GetRGBA8SNorm(i, normal) : data.GetVector3(i, normal);
            var t = !hasUV ? Vector2.Zero : uvType == VertexComponentType.Half2 ?
                (Vector2)data.GetHalf2(i, uv) : data.GetVector2(i, uv);
            if (!float.IsFinite(t.X) || !float.IsFinite(t.Y)) { usable = false; t = Vector2.Zero; }
            if (n.LengthSquared() < 0.01f) usable = false;
            if (rigid)
            {
                p = Vector3.TransformCoordinate(p, rest);
                n = Vector3.TransformNormal(n, normalMatrix);
            }
            WriteVector(vertices, Vector3.Transform(p * entity.Scale, entity.Orientation) + delta);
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

    // Legacy daylight observations support this narrow yaw rule for slightly
    // tilted exterior placements. Steeper rotations can be intentional even
    // when ALLOW_FULL_ROTATION is clear. Preserve the authored rotation angle.
    const string PlacementPolicy = "gtageo-placement-v1";
    static Quaternion PlacementRotation(YmapEntityDef e) => e.MloParent != null || e.IsMlo
        ? e.Orientation : YawRotation(e.Orientation, (uint)e.CEntityDef.flags);

    static Quaternion YawRotation(Quaternion q, uint flags)
    {
        const uint AllowFullRotation = 1;
        if ((flags & AllowFullRotation) != 0 ||
            Math.Max(Math.Abs(q.X), Math.Abs(q.Y)) > .05f ||
            Math.Sqrt(q.X*q.X + q.Y*q.Y) < Math.Sin(.01 * Math.PI / 180)) return q;
        double half = Math.Sign(q.Z) * Math.Acos(Math.Clamp((double)q.W, -1, 1));
        return new Quaternion(0, 0, (float)Math.Sin(half), (float)Math.Cos(half));
    }

    // This small sidecar upgrades old surveys and packed worlds without
    // rewriting or re-extracting the original High vertex streams.
    void PlacementCatalog(string destination)
    {
        var changes = new List<object>();
        var vegetation = new SortedSet<uint>();
        foreach (var file in maps)
        {
            var map = RpfFile.GetFile<YmapFile>(file);
            if (map.GrassInstanceBatches != null)
                foreach (var b in map.GrassInstanceBatches) vegetation.Add(b.Batch.archetypeName);
            foreach (var e in map.AllEntities ?? Array.Empty<YmapEntityDef>())
            {
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                var q = e.Orientation;
                var yaw = PlacementRotation(e);
                if (yaw == q) continue;
                changes.Add(new {map=file.NameLower, entity=e.Index, hash=e.CEntityDef.archetypeName.Hash,
                    position=Components(e.Position), flags=(uint)e.CEntityDef.flags,
                    original=new[]{q.X,q.Y,q.Z,q.W}, rotation=new[]{yaw.X,yaw.Y,yaw.Z,yaw.W}});
            }
        }
        var shapes = new Dictionary<uint,float[]>();
        foreach (uint key in vegetation)
        {
            if (!types.TryGetValue(key, out var type)) continue;
            float radius=0, lo=float.MaxValue, hi=float.MinValue;
            foreach (var (model, _) in Drawables(type, out _))
            foreach (var part in model.DrawableModels?.High ?? Array.Empty<DrawableModel>())
            {
                if (!RestPose(model, part, out var rest, out _)) continue;
                foreach (var g in part.Geometries)
                {
                    var v = g.VertexData;
                    if (v == null || g.IndexBuffer?.Indices == null || g.Shader == null) continue;
                    for (int i=0; i<v.VertexCount; ++i)
                    {
                        var p = Vector3.TransformCoordinate(v.GetVector3(i, (int)VertexSemantics.Position), rest);
                        radius = Math.Max(radius, MathF.Sqrt(p.X*p.X+p.Y*p.Y));
                        lo = Math.Min(lo,p.Z);
                        hi = Math.Max(hi,p.Z);
                    }
                }
            }
            if (radius > 0 && hi > lo) shapes.Add(key, new[]{radius,lo,hi});
        }
        using var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write);
        JsonSerializer.Serialize(output, new {format=PlacementPolicy, changes, shapes});
        Console.WriteLine($"{changes.Count} rotation candidates, {shapes.Count}/{vegetation.Count} model bounds");
    }

    IEnumerable<YmapEntityDef> Entities(YmapFile map, Vector3 center, float radius)
    {
        foreach (var e in map.AllEntities)
        {
            if (!interiors || !e.IsMlo || !types.TryGetValue(e.CEntityDef.archetypeName, out var type)
                || !(type is MloArchetype))
            {
                if (rich) e.Orientation = PlacementRotation(e);
                yield return e;
                continue;
            }
            var local = Vector3.Transform(center - e.Position, Quaternion.Invert(e.Orientation));
            if (Vector3.Distance(local, Vector3.Clamp(local, type.BBMin * e.Scale, type.BBMax * e.Scale)) > radius)
                continue;
            // Use only the base interior. Runtime choices of optional sets are unknown.
            e.SetArchetype(type);
            e.MloInstance.UpdateEntities();
            foreach (var child in e.MloInstance.Entities ?? Array.Empty<YmapEntityDef>()) yield return child;
        }
    }

    // Procedural placements have their own bounds. Many of these maps have no
    // AllEntities at all. Preserve the packed records, never invent a solid mesh.
    void Grass(List<object> batches, YmapFile map, string name, Vector3 center, float radius)
    {
        if (map.GrassInstanceBatches == null) return;
        for (int i = 0; i < map.GrassInstanceBatches.Length; i++)
        {
            var b = map.GrassInstanceBatches[i];
            if (Vector3.Distance(center, Vector3.Clamp(center, b.AABBMin, b.AABBMax)) > radius) continue;
            var step = (b.AABBMax - b.AABBMin) / 65536f;
            using var bytes = new MemoryStream();
            using var output = new BinaryWriter(bytes);
            foreach (var p in b.Instances)
            {
                if (Vector3.Distance(center, b.AABBMin + step * p.Position.XYZ()) > radius) continue;
                output.Write(p.Position.u0); output.Write(p.Position.u1); output.Write(p.Position.u2);
                output.Write(p.NormalX); output.Write(p.NormalY);
                output.Write(p.Color.b0); output.Write(p.Color.b1); output.Write(p.Color.b2);
                output.Write(p.Scale); output.Write(p.Ao);
                output.Write(p.Pad.b0); output.Write(p.Pad.b1); output.Write(p.Pad.b2);
            }
            if (bytes.Length == 0) continue;
            var def = b.Batch;
            uint hash = def.archetypeName;
            string asset = models.GetValueOrDefault(hash)?.NameLower;
            batches.Add(new { map = name, batch = i, hash, asset, min = Components(b.AABBMin),
                max = Components(b.AABBMax), scaleRange = Components(def.ScaleRange),
                orientToTerrain = def.OrientToTerrain, lodDist = def.lodDist,
                lodFadeStartDist = def.LodFadeStartDist, lodInstFadeRange = def.LodInstFadeRange,
                instances = bytes.ToArray() });
        }
    }

    void Survey(string folder, float radius, double[] xyz, string capture = null, HashSet<uint> only = null)
    {
        if (xyz == null || xyz.Length != 3 || xyz.Any(x => !float.IsFinite((float)x)))
            throw new InvalidDataException("Expected a finite camera centre");
        var center = new Vector3((float)xyz[0], (float)xyz[1], (float)xyz[2]);
        if (Directory.Exists(folder)) throw new IOException("Choose a fresh output folder: " + folder);
        Directory.CreateDirectory(folder);
        if (rich) Directory.CreateDirectory(Path.Combine(root, "textures"));
        channels.Clear();
        var groups = new List<object>();
        var grassBatches = rich ? new List<object>() : null;
        var counts = new Dictionary<string, int>();
        void Count(string key) => counts[key] = counts.GetValueOrDefault(key) + 1;
        using var vertices = new BinaryWriter(File.Create(Path.Combine(folder, "vertices.f32")));
        using var indices = new BinaryWriter(File.Create(Path.Combine(folder, "faces.i32")));
        using var raw = rich ? new BinaryWriter(File.Create(Path.Combine(folder, "source.bin"))) : null;
        foreach (var file in maps)
        {
            // Reuse the static map extents across the batch, without retaining decoded maps.
            if (mapBounds.TryGetValue(file, out var box) &&
                Vector3.Distance(center, Vector3.Clamp(center, box.min, box.max)) > radius) continue;
            var map = RpfFile.GetFile<YmapFile>(file);
            var bounds = map.CMapData;
            var lo = bounds.entitiesExtentsMin;
            var hi = bounds.entitiesExtentsMax;
            if (rich && only == null && map.GrassInstanceBatches != null)
            {
                // Include a one-metre halo for uncertainty near the sphere boundary.
                foreach (var b in map.GrassInstanceBatches)
                {
                    lo = Vector3.Min(lo, b.AABBMin - Vector3.One);
                    hi = Vector3.Max(hi, b.AABBMax + Vector3.One);
                }
                Grass(grassBatches, map, file.NameLower, center, radius + 1);
            }
            mapBounds[file] = (lo, hi);
            if (map.AllEntities == null || Vector3.Distance(center, Vector3.Clamp(center,
                    bounds.entitiesExtentsMin, bounds.entitiesExtentsMax)) > radius) continue;
            foreach (var e in Entities(map, center, radius))
            {
                if (only != null && !only.Contains(e.CEntityDef.archetypeName)) continue;
                var level = e.CEntityDef.lodLevel;
                if (level != Lod.LODTYPES_DEPTH_HD && level != Lod.LODTYPES_DEPTH_ORPHANHD) continue;
                if (!types.TryGetValue(e.CEntityDef.archetypeName, out var type))
                {
                    if (Vector3.Distance(center, e.Position) <= radius)
                        Count(composites.TryGetValue(e.CEntityDef.archetypeName, out var c) && c.StartImapFile.Hash != 0
                            ? "map_composite_near_origin" : "unknown_archetype_near_origin");
                    continue;
                }
                if (e.Scale.X <= 0 || e.Scale.Y <= 0 || e.Scale.Z <= 0) { Count("invalid_scale"); continue; }
                var local = Vector3.Transform(center - e.Position, Quaternion.Invert(e.Orientation));
                var nearest = Vector3.Clamp(local, type.BBMin * e.Scale, type.BBMax * e.Scale);
                if (Vector3.Distance(local, nearest) > radius) continue;
                var drawables = Drawables(type, out var source);
                if (drawables.Length == 0) { Count("unresolved_" + type.BaseArchetypeDef.assetType); continue; }
                if (!drawables.Any(p => p.Model.DrawableModels?.High != null)) { Count("no_high"); continue; }
                Count(level.ToString());
                if (supplementalTypes.Contains(type.Hash)) Count("x64c_placement");
                if (composites.ContainsKey(type.Hash)) Count("composite_start_placement");
                var lodTriangles = new int[4];
                foreach (var (drawable, _) in drawables)
                {
                    var lods = drawable.DrawableModels;
                    lodTriangles[0] += Triangles(lods?.High);
                    lodTriangles[1] += Triangles(lods?.Med);
                    lodTriangles[2] += Triangles(lods?.Low);
                    lodTriangles[3] += Triangles(lods?.VLow);
                }
                uint? timeFlags = type is TimeArchetype timed ? timed.TimeFlags : null;
                foreach (var (model, cloth) in drawables)
                foreach (var part in model.DrawableModels?.High ?? Array.Empty<DrawableModel>())
                {
                    if (!RestPose(model, part, out var rest, out var pose))
                    {
                        Count(model is FragDrawable ? "unsupported_fragment_pose" : "skipped_rigged_part");
                        continue;
                    }
                    if (pose != null) Count(model is not FragDrawable ? "prop_skin_bind" :
                                            part.HasSkin != 0 ? "fragment_skin_bind" : "fragment_rigid");
                    if (cloth) Count("fragment_cloth_part");
                    foreach (var g in part.Geometries)
                    {
                        if (g.Shader == null || g.VertexData == null) { Count("missing_geometry_data"); continue; }
                        var stream = rich ? RecordSource(raw, g, e, checked((int)(vertices.BaseStream.Position / 32)), pose) : null;
                        var usable = Geometry(vertices, indices, e, xyz, g, rest);
                        groups.Add(new { map = file.NameLower, entity = e.Index, interior = e.MloParent?.Index,
                            asset = source.NameLower, cloth, timeFlags,
                            hash = type.Hash.Hash, level = level.ToString(), lodTriangles, usable, stream,
                            renderMask = part.RenderMask,
                            triangles = g.IndexBuffer.Indices.Length / 3, material = Material(folder, g.Shader, model, type) });
                    }
                }
            }
        }
        if (groups.Count == 0) throw new InvalidDataException("No static High geometry in the selected region.");
        var scene = new { capture, center = xyz, radius,
                          placementPolicy = rich ? PlacementPolicy : null,
                          fragmentPose = fragments.Count > 0 ? "intact-bind-v1" : null, counts, grassBatches, groups };
        File.WriteAllText(Path.Combine(folder, "scene.json"), JsonSerializer.Serialize(scene));
        Console.WriteLine($"{folder}  {groups.Count} groups  {indices.BaseStream.Position / 12} triangles");
    }

    static void Main(string[] args)
    {
        if (args.Length == 4 && args[2] == "--placement-catalog")
        {
            var extractor = new Extract(args[0], args[1], Path.GetDirectoryName(Path.GetFullPath(args[3])),
                                        true, true, true, new HashSet<string>());
            extractor.PlacementCatalog(args[3]);
            return;
        }
        // Upgrade visibility on saved High streams without rebuilding their geometry.
        if (args.Length == 3 && args[1] == "--time-flags")
        {
            var table = new Dictionary<uint, Archetype>();
            foreach (var (entry, supplemental) in Archives(args[0], false))
                if (entry.NameLower.EndsWith(".ytyp")) IndexTypes(entry, supplemental, table);
            var flags = table.Values.OfType<TimeArchetype>()
                .ToDictionary(t => t.Hash.Hash, t => t.TimeFlags);
            using var output = new FileStream(args[2], FileMode.CreateNew, FileAccess.Write);
            JsonSerializer.Serialize(output, new { format = "gtageo-time-flags-v1", flags });
            return;
        }
        if (args.Length < 5) throw new ArgumentException("game_dir Shaders.xml output_dir radius_m capture_dir [...]");
        float radius = float.Parse(args[3], CultureInfo.InvariantCulture);
        if (!float.IsFinite(radius) || radius <= 0) throw new ArgumentOutOfRangeException("radius_m");
        var options = args.Skip(4).Where(s => s.StartsWith("--")).ToArray();
        if (options.Any(s => s != "--rich" && s != "--fragments" && s != "--interiors" &&
            !s.StartsWith("--reference=") && !s.StartsWith("--centers=")))
            throw new ArgumentException("Unknown option");
        var references = options.Where(s => s.StartsWith("--reference=")).SelectMany(s => s.Substring(12).Split(','))
            .ToHashSet(StringComparer.OrdinalIgnoreCase);
        var batch = options.SingleOrDefault(s => s.StartsWith("--centers="));
        var captures = args.Skip(4).Except(options).ToArray();
        if ((batch != null) == (captures.Length > 0))
            throw new ArgumentException("Provide either --centers=path or one or more capture directories");
        var reader = new Extract(args[0], args[1], args[2], options.Contains("--rich"),
                                 options.Contains("--fragments"), options.Contains("--interiors"), references);
        if (batch != null)
        {
            var jobs = JsonSerializer.Deserialize<Dictionary<string, double[]>>(File.ReadAllText(batch.Substring(10)));
            if (jobs == null || jobs.Count == 0) throw new InvalidDataException("Empty centre batch");
            foreach (var pair in jobs)
            {
                if (pair.Key.Length != 32 || !pair.Key.All(c => "0123456789abcdef".Contains(c)))
                    throw new InvalidDataException("Invalid scene ID");
                reader.Survey(Path.Combine(args[2], "scenes", pair.Key), radius, pair.Value);
            }
        }
        foreach (var capture in captures)
        {
            var dir = new DirectoryInfo(capture);
            using var record = JsonDocument.Parse(File.ReadAllText(Path.Combine(dir.FullName, "capture.json")));
            var center = record.RootElement.GetProperty("ground_center").EnumerateArray().Select(v => v.GetDouble());
            reader.Survey(Path.Combine(args[2], dir.Parent.Name, dir.Name), radius, center.ToArray(), dir.FullName);
        }
        if (references.Count > 0)
            throw new InvalidDataException("Did not find requested YDRs: " + string.Join(", ", references));
    }
}
