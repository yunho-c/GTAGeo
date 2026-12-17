using GTA;
using GTA.Native;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;

namespace DataGeneration
{
    // CaptureMapPanoramas can occupy the main script for an entire batch.
    // This separate script continues applying the frame-scoped natives during Wait().
    public sealed class StaticSceneGuard : Script
    {
        private static bool active;
        private static bool zeroWind, inView;
        private static int windChecks;
        private static float peakBefore, peakAfter;
        private static int frames, sweeps, vehicles, peds, lastViewFrame, views;
        private static readonly Dictionary<int, Tuple<Entity, int>> hidden =
            new Dictionary<int, Tuple<Entity, int>>();

        public StaticSceneGuard()
        {
            Interval = 0;
            Tick += OnFrame;
            Aborted += (sender, args) => Stop();
        }

        private static void ApplyWind()
        {
            if (!zeroWind) return;
            float before = Function.Call<float>(Hash.GET_WIND_SPEED);
            Function.Call(Hash.SET_WIND, 0f);
            Function.Call(Hash.SET_WIND_SPEED, 0f);
            // Only measure while a view is being rendered, after weather settling.
            if (!inView) return;
            ++windChecks;
            peakBefore = Math.Max(peakBefore, Math.Abs(before));
            peakAfter = Math.Max(peakAfter, Math.Abs(Function.Call<float>(Hash.GET_WIND_SPEED)));
        }

        private static void Suppress()
        {
            ApplyWind();
            // The game can bring the minimap back partway through a long batch.
            // This overlay appears in RGB but has no world depth or stencil label.
            Function.Call(Hash.HIDE_HUD_AND_RADAR_THIS_FRAME);
            Function.Call(Hash.DISPLAY_RADAR, false);
            Function.Call(Hash.DISPLAY_HUD, false);
            Function.Call(Hash.SET_VEHICLE_DENSITY_MULTIPLIER_THIS_FRAME, 0f);
            Function.Call(Hash.SET_RANDOM_VEHICLE_DENSITY_MULTIPLIER_THIS_FRAME, 0f);
            Function.Call(Hash.SET_PARKED_VEHICLE_DENSITY_MULTIPLIER_THIS_FRAME, 0f);
            Function.Call(Hash.SET_PED_DENSITY_MULTIPLIER_THIS_FRAME, 0f);
            Function.Call(Hash.SET_SCENARIO_PED_DENSITY_MULTIPLIER_THIS_FRAME, 0f, 0f);
        }

        private static void Hide(Entity entity, ref int count)
        {
            if (!entity.Exists() || !entity.IsVisible) return;
            hidden[entity.Handle] = Tuple.Create(entity, entity.Model.Hash);
            entity.IsVisible = false;
            ++count;
        }

        private static void Sweep()
        {
            if (!active) return;
            ++sweeps;
            var player = Game.Player.Character;
            foreach (var ped in World.GetAllPeds())
                if (ped != player && ped.Exists() && !Function.Call<bool>(Hash.IS_PED_A_PLAYER, ped))
                    Hide(ped, ref peds);
            foreach (var vehicle in World.GetAllVehicles()) Hide(vehicle, ref vehicles);
        }

        private void OnFrame(object sender, EventArgs args)
        {
            if (!active) return;
            Suppress();
            if ((++frames % 5) == 0) Sweep();
        }

        public static void BeginStation()
        {
            if (Function.Call<bool>(Hash.NETWORK_IS_SESSION_ACTIVE) || Function.Call<bool>(Hash.GET_MISSION_FLAG))
                throw new InvalidOperationException("Static capture requires offline Story Mode free roam.");
            active = true;
            zeroWind = GlobalConfig.Config.Generation.ZeroWind;
            inView = false;
            windChecks = 0;
            peakBefore = peakAfter = 0f;
            frames = sweeps = vehicles = peds = views = lastViewFrame = 0;
            Suppress();
            Sweep();
        }

        public static void AfterTeleport()
        {
            if (!active) return;
            Sweep();
            Script.Wait(150);
            Sweep();
        }

        public static void BeforeView()
        {
            if (!active) return;
            Sweep();
            lastViewFrame = frames;
            inView = true;
            ApplyWind();
        }

        public static void AfterView()
        {
            if (!active) return;
            if (frames <= lastViewFrame)
                throw new InvalidOperationException("Static scene script did not tick during capture.");
            ApplyWind();
            inView = false;
            ++views;
        }

        public static void FinishStation(string directory, string prefix)
        {
            if (!active) return;
            string evidence = string.Join(",", frames, sweeps, vehicles, peds, views);
            if (zeroWind)
                evidence += string.Format(CultureInfo.InvariantCulture, ",{0},{1:R},{2:R}",
                    windChecks, peakBefore, peakAfter);
            File.WriteAllText(Path.Combine(directory, prefix + "_static.csv"), evidence);
        }

        public static void Stop()
        {
            active = inView = false;
            if (zeroWind)
            {
                // Return control to the current weather, including on script abort.
                Function.Call(Hash.SET_WIND_SPEED, -1f);
                Function.Call(Hash.SET_WIND, -1f);
                zeroWind = false;
            }
            foreach (var entry in hidden.Values)
            {
                var entity = entry.Item1;
                if (entity.Exists() && entity.Model.Hash == entry.Item2) entity.IsVisible = true;
            }
            hidden.Clear();
        }
    }
}
