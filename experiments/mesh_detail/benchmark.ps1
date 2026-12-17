# SPDX-License-Identifier: GPL-3.0-or-later
# Reproduce the local Legacy benchmark, or verify a completed run in place.
#Requires -Version 7.3
param(
    [string]$Work = "data\mesh-probe",
    [string]$OutputRoot,
    [string]$Game = "C:\Program Files (x86)\Steam\steamapps\common\Grand Theft Auto V",
    [string]$Atlas = "E:\GTAGeo-data\road-runs\20m\jxl-d05-mm-v1\augmentation-20261211",
    [string]$Pilot = "$HOME\Documents\GTAV\augmentation-pilot-20261211",
    [string]$Frames = "$HOME\Documents\GTAV\RenderDoc captures",
    [string]$Dotnet = "C:\Program Files\dotnet\x64\dotnet.exe",
    [string]$Python = ".venv\Scripts\python.exe",
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$Work = (Resolve-Path -LiteralPath $Work).Path
$tools = "$Work\quality"
$blender = "$tools\blender\Scripts\python.exe"
$oldPython = $env:PYTHONPATH
$oldNode = $env:NODE_PATH
$oldBlender = $env:BLENDER_USER_RESOURCES
if (!$OutputRoot) {
    $OutputRoot = if ($VerifyOnly) { $tools } else { "$Work\run-$(Get-Date -Format yyyyMMdd-HHmmss)" }
}
$release = Join-Path $OutputRoot "release"
$check = Join-Path $OutputRoot "confirmation"
$gate = "$release\station-02988\2200-overcast"
$hills = "$release\station-08\1100-overcast"
$frameA = "$release\GTA5_frame4907\raw"
$frameB = "$release\GTA5_frame2053\raw"

function Invoke-MeshAnalysis([string]$Script, [string[]]$Options) {
    $env:PYTHONPATH = "$Work\pydeps"
    & $Python -B -u -X utf8 "$PSScriptRoot\$Script.py" @Options
}
function Invoke-MeshBlender([string]$Script, [string[]]$Options) {
    $env:PYTHONPATH = "$tools\addons\Sollumz"
    & $blender -B -u -X utf8 "$PSScriptRoot\$Script.py" @Options
}

try {
    $env:BLENDER_USER_RESOURCES = "$tools\user"
    $env:NODE_PATH = "$tools\validator\node_modules"
    if (!$VerifyOnly) {
        if (Test-Path -LiteralPath $OutputRoot) { throw "Choose a fresh run directory." }
        $captures = (Get-ChildItem -LiteralPath $Frames -Recurse -File -Filter "*.rdc" |
            Where-Object Name -in "GTA5_frame4907.rdc","GTA5_frame2053.rdc","GTA5_frame2724.rdc").FullName
        Invoke-MeshAnalysis "gbuffer" (@($OutputRoot) + $captures)
        $refs = @(
            "prop_fnclink_07gate2", "sc1_30_church", "sc1_30_church_railings", "ch2_04_land02",
            "ch2_04_land06", "sc1_19_carpk", "cs6_roadsc20", "prop_palm_huge_01a", "sc1_rd_r4_t_03",
            "ch2_05e_res5", "hw1_26_build01", "fwy_02_rd_12", "prop_tree_cedar_02", "id2_00_dam",
            "prop_bush_lrg_04d", "ch2_05c_b1", "v_24_bdrm_mesh_rugs"
        ) | ForEach-Object { "$_.ydr" }
        $pairs = @("$Atlas\station-02988\2200-overcast", "$OutputRoot\GTA5_frame4907\raw",
                   "$OutputRoot\GTA5_frame2053\raw")
        $pairs += @(8,5,7,4,6,3,2,1 | ForEach-Object { "$Pilot\station-0$_\1100-overcast" })
        $pairs += @("00390","00410","02957","02986","02984","02985","00101","00501","00701","01001",
                    "01301","01701","02001","02301","02601","03501","03901","04201" |
                    ForEach-Object { "$Atlas\station-$_\2200-overcast" })
        $fresh = @(250,750,1250,1750,2250,2750,3250,3750 | ForEach-Object {
            "$Atlas\station-$('{0:00000}' -f $_)\0630-foggy"
        })
        $reader = @("$Work\MeshDetail.dll", $Game, "$Work\pydeps\szio\gta5\Shaders.xml")
        & $Dotnet @reader $release 45 --rich --fragments --interiors "--reference=$($refs -join ',')" @pairs
        & $Dotnet @reader $check 45 --rich --fragments --interiors @fresh
        Invoke-MeshBlender "sollumz_reference" @("$release\reference")
        foreach ($set in @($release, $check)) {
            Invoke-MeshAnalysis "validate" @($set,"--sample-zero","--visible","--stride","2","--out","calibrated-s2.json")
        }
        Invoke-MeshAnalysis "normal_audit" @($frameA,$frameB)
        foreach ($rank in 1..4) {
            Invoke-MeshAnalysis "relief" @($frameA,"--group","425","--rank",$rank)
        }
        Invoke-MeshAnalysis "gate" @($gate,"$release\station-02985\2200-overcast",
            "$release\station-02984\2200-overcast","--groups","181","183")
        foreach ($trial in @("02957 6 109","02986 6 56 57","02988 6 298","00390 3 453 460",
                             "00390 6 553","00410 6 444","04 3 0")) {
            $number,$level,$groups = $trial.Split(" ")
            $folder = (Get-ChildItem -Path "$release\station-$number\*\scene.json").DirectoryName
            $options = @($folder,"--sample-zero","--stride","2","--levels",$level)
            foreach ($group in $groups) { $options += @("--trial", $group) }
            Invoke-MeshAnalysis "analyze" $options
        }
        Invoke-MeshAnalysis "export_glb" @($gate, "$release\station-04\1100-overcast",
            "$release\station-05\1100-overcast", "$release\station-07\1100-overcast", $frameA)
        Invoke-MeshAnalysis "export_glb" @($hills,"--resolution","2048")
        Invoke-MeshAnalysis "export_glb" @($gate,"--panels","181","183")
        Invoke-MeshBlender "inspect_scene" @($gate,"--samples","32","--width","1800")
        Invoke-MeshBlender "inspect_scene" @($gate,"--wire","--position","0.85","-1.75","-1.46",
            "--target","4","0.45","-1.51","--lens","39")
        Invoke-MeshBlender "inspect_scene" @($hills,"--samples","20","--width","1440",
            "--position","-1","-1","-0.4","--target","7","6","-0.2","--lens","27")
    }

    Invoke-MeshAnalysis "compare_sollumz" @($release,"$release\reference")
    $glbs = Get-ChildItem -Path "$release\*\*\*.glb" -File
    $originals = @($glbs | Where-Object Name -eq "high.glb")
    if ($originals.Count -ne 6 -or $glbs.Count -ne 7) { throw "Incomplete preview set" }
    Invoke-MeshBlender "verify_blender" $originals.DirectoryName
    Invoke-MeshBlender "verify_blender" @($gate,"--wire")
    Invoke-MeshBlender "verify_blender" @($gate,$hills,"--packed")
    Invoke-MeshBlender "verify_blender" @($gate,"--wire","--packed")
    & node "$PSScriptRoot\audit_glb.cjs" $glbs.FullName
    Invoke-MeshAnalysis "report" @($OutputRoot)
} finally {
    $env:PYTHONPATH = $oldPython
    $env:NODE_PATH = $oldNode
    $env:BLENDER_USER_RESOURCES = $oldBlender
}
