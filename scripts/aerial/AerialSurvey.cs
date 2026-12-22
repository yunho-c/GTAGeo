// SPDX-License-Identifier: GPL-3.0-or-later
// Compiled into a private copy of the O16W recorder. Coordinates are camera
// centres, never road elevations. Only the offline map request can start a run.
using GTA;
using GTA.Math;
using GTA.Native;
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;

namespace DataGeneration
{
    public static partial class DataGenerator
    {
        // Bearing of the optical axis. All five pinholes share one centre.
        private static Vector3 SurveyRotation(char face)
        {
            switch (face)
            {
                case 'D': return new Vector3(-90f, 0f, 0f);
                case 'N': return new Vector3(-55f, 0f, 0f);
                case 'E': return new Vector3(-55f, 0f, -90f);
                case 'S': return new Vector3(-55f, 0f, 180f);
                case 'W': return new Vector3(-55f, 0f, 90f);
                default: throw new InvalidDataException("Unknown camera bearing");
            }
        }

        internal static void CaptureSurvey(GameState state)
        {
            var paths = GlobalConfig.Config.Paths;
            string root = paths.Data, output = paths.DataAerialView;
            try
            {
                var render = new RenderDoc(root);
                var logger = new MetadataLogger(root);
                string[] lines = File.ReadAllLines(Path.Combine(root, "aerial-route.tsv"));
                if (lines.Length == 0 || state.TrainerActive || !GlobalConfig.Config.Generation.StaticScene)
                    throw new InvalidOperationException("Expected an offline static survey.");
                // A flight can override the original 11:00 fog-suppressed survey.
                string conditionPath = Path.Combine(root, "aerial-condition.tsv");
                bool custom = File.Exists(conditionPath);
                int fogSuppression = 0;
                var clock = new TimeSpan(11, 0, 0);
                string weather = "EXTRASUNNY";
                if (custom)
                {
                    var condition = File.ReadAllText(conditionPath).TrimEnd('\r', '\n').Split('\t');
                    if ((condition.Length != 2 && condition.Length != 3) ||
                        !TimeSpan.TryParseExact(condition[0], @"hh\:mm", CultureInfo.InvariantCulture, out clock) ||
                        !GlobalConfig.Config.Random.WeatherTypes.Contains(condition[1]))
                        throw new InvalidDataException("Invalid aerial clock or weather");
                    if (condition.Length == 3 && (!int.TryParse(condition[2], NumberStyles.None,
                        CultureInfo.InvariantCulture, out fogSuppression) || fogSuppression < 1 || fogSuppression > 100))
                        throw new InvalidDataException("Invalid fog suppression percentage");
                    weather = condition[1];
                }
                Directory.CreateDirectory(output);
                state.EnableNoClip();
                state.EnableFpv();
                state.SetTime(clock.Hours, clock.Minutes, 0);
                state.SetWeather(weather);
                Function.Call(Hash.PAUSE_CLOCK, true);
                Script.Wait(custom ? 5000 : 2000);
                foreach (string line in lines)
                {
                    if (File.Exists(Path.Combine(root, "stop"))) break;
                    WaitForBattery();
                    string[] fields = line.Split('\t');
                    int id = int.Parse(fields[0], CultureInfo.InvariantCulture);
                    string name = "aerial_" + id.ToString("D7", CultureInfo.InvariantCulture);
                    var values = fields.Skip(1).Take(6).Select(v => float.Parse(v, CultureInfo.InvariantCulture)).ToArray();
                    var center = new Vector3(values[0], values[1], values[2]);
                    string faces = fields.Length == 7 ? "D" : fields[7];
                    if (fields.Length > 8 || faces.Length == 0 || faces.Distinct().Count() != faces.Length)
                        throw new InvalidDataException("Invalid camera list");
                    var rotations = faces.Select(SurveyRotation).ToArray();
                    float fov = values[3];
                    int size = (int)values[4], settle = (int)values[5];
                    File.WriteAllText(Path.Combine(root, "active-row.txt"), name);
                    var watch = Stopwatch.StartNew();
                    StaticSceneGuard.BeginStation();
                    state.SetTime(clock.Hours, clock.Minutes, 0);
                    state.SetWeather(weather);
                    using (var view = new FirstView())
                    {
                        long moved = 0;
                        GameData.TeleportPlayer(center, null, state, () => {
                            view.Active = GameData.CreateCamera(center, rotations[0], fov);
                            moved = watch.ElapsedMilliseconds;
                        });
                        // The prepared-camera path already includes a 1000 ms hold.
                        if (settle > 1000) Script.Wait(settle - 1000);
                        StaticSceneGuard.AfterTeleport();
                        int[] actual = GameData.GetResolution();
                        if (actual[0] != size || actual[1] != size)
                            throw new InvalidDataException("Requested " + size + ", measured " + string.Join("x", actual));
                        state.EnableVisualModifier(preserveAtmosphere: custom && fogSuppression == 0);
                        state.EnableFreeze();
                        try
                        {
                            // EnableVisualModifier installs INT_NO_fogALPHA. Its strength
                            // must be set again after each station's modifier reset.
                            if (fogSuppression > 0)
                                Function.Call(Hash.SET_TIMECYCLE_MODIFIER_STRENGTH, fogSuppression / 100f);
                            var pending = new ReplayWindow();
                            long ready = watch.ElapsedMilliseconds;
                            for (int i = 0; i < faces.Length; ++i)
                            {
                                StaticSceneGuard.BeforeView();
                                string key = faces[i] == 'D' ? name : name + "_" + faces[i];
                                RenderSingleView(render, logger, output, key, center, rotations[i], fov,
                                    turnSettleMs: GlobalConfig.Config.Generation.PanoramaTurnSettleMs,
                                    pending: pending, depthFace: true, prepared: i == 0 ? view : null);
                                StaticSceneGuard.AfterView();
                            }
                            long taken = watch.ElapsedMilliseconds;
                            pending.Drain();
                            StaticSceneGuard.FinishStation(output, name);
                            if (fogSuppression > 0)
                            {
                                int index = Function.Call<int>(Hash.GET_TIMECYCLE_MODIFIER_INDEX);
                                if (index < 0) throw new InvalidOperationException("Missing aerial fog modifier");
                                File.WriteAllText(Path.Combine(output, name + ".fog"),
                                    string.Format(CultureInfo.InvariantCulture, "{0}\t{1}", fogSuppression, index));
                            }
                            // Publish the checkpoint only after the depth worker closed all files.
                            string marker = Path.Combine(output, name + ".ready");
                            File.WriteAllText(marker + ".tmp", string.Join(",", moved, ready, taken, watch.ElapsedMilliseconds));
                            File.Move(marker + ".tmp", marker);
                        }
                        finally
                        {
                            state.DisableFreeze();
                            state.DisableVisualModifier();
                        }
                    }
                }
                File.WriteAllText(Path.Combine(root, "survey.done"), "closed");
            }
            catch (Exception ex)
            {
                File.WriteAllText(Path.Combine(root, "survey.error"), ex.ToString());
            }
            finally
            {
                StaticSceneGuard.Stop();
                Function.Call(Hash.PAUSE_CLOCK, false);
                Function.Call(Hash.CLEAR_WEATHER_TYPE_PERSIST);
                state.DisableNoClip();
                state.DisableFpv();
            }
        }
    }
}
