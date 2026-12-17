using GTA;
using GTA.Math;
using GTA.Native;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;

namespace DataGeneration
{
    // A map run can pin the environment for each output prefix, including on retry.
    public sealed class CaptureConditions
    {
        private readonly Dictionary<string, Tuple<TimeSpan, string>> rows =
            new Dictionary<string, Tuple<TimeSpan, string>>(StringComparer.Ordinal);
        private readonly Dictionary<string, Vector3> centers = new Dictionary<string, Vector3>();

        public Vector3? CameraCenter(string prefix) =>
            centers.TryGetValue(prefix, out Vector3 center) ? (Vector3?)center : null;

        private static float Coordinate(string field)
        {
            if (!float.TryParse(field, NumberStyles.Float, CultureInfo.InvariantCulture, out float value) ||
                float.IsNaN(value) || float.IsInfinity(value))
                throw new InvalidDataException("Invalid panorama camera coordinate: " + field);
            return value;
        }

        public static CaptureConditions Load(string data, RenderTargets targets)
        {
            string path = Path.Combine(data, "capture-conditions.csv");
            if (targets == null || !File.Exists(path)) return null;
            var conditions = new CaptureConditions();
            string[] lines = File.ReadAllLines(path);
            bool withCenters = lines.FirstOrDefault() == "prefix;time;weather;camera_x;camera_y;camera_z";
            if (!withCenters && lines.FirstOrDefault() != "prefix;time;weather")
                throw new InvalidDataException("Invalid capture condition header in " + path);
            foreach (string line in lines.Skip(1))
            {
                string[] fields = line.Split(';');
                if (fields.Length != (withCenters ? 6 : 3) ||
                    !TimeSpan.TryParseExact(fields[1], @"hh\:mm", CultureInfo.InvariantCulture, out TimeSpan clock) ||
                    !GlobalConfig.Config.Random.WeatherTypes.Contains(fields[2]))
                    throw new InvalidDataException("Invalid capture condition: " + line);
                conditions.rows.Add(fields[0], Tuple.Create(clock, fields[2]));
                if (withCenters)
                    conditions.centers.Add(fields[0], new Vector3(Coordinate(fields[3]), Coordinate(fields[4]), Coordinate(fields[5])));
            }
            var prefixes = targets.Locations.Select((target, i) =>
                string.Format(CultureInfo.InvariantCulture, "{0}_{1:D7}", target.Setting.ToFileString(), i));
            if (!new HashSet<string>(prefixes).SetEquals(conditions.rows.Keys))
                throw new InvalidDataException("Capture conditions must match every render target prefix.");
            return conditions;
        }

        public void Apply(string prefix, GameState state)
        {
            var condition = rows[prefix];
            state.SetWeather(condition.Item2);
            state.SetTime(condition.Item1.Hours, condition.Item1.Minutes, 0);
            Function.Call(Hash.PAUSE_CLOCK, true);
            Script.Wait(GlobalConfig.Config.Generation.WaitAfterChange);
        }

        public void Release()
        {
            Function.Call(Hash.PAUSE_CLOCK, false);
            Function.Call(Hash.CLEAR_WEATHER_TYPE_PERSIST);
        }
    }
}
