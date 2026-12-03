// RenderDoc's D3D11 depth/stencil texture export selects sample zero for MSAA depth.
Texture2D<float> depthSingle : register(t0);
Texture2D<uint2> stencilSingle : register(t1);
Texture2DMS<float> depthMulti : register(t0);
Texture2DMS<uint2> stencilMulti : register(t1);
RWTexture2D<uint2> result : register(u0);

[numthreads(8, 8, 1)]
void Single(uint3 pos : SV_DispatchThreadID)
{
    result[pos.xy] = uint2(asuint(depthSingle.Load(int3(pos.xy, 0))), stencilSingle.Load(int3(pos.xy, 0)).g);
}

[numthreads(8, 8, 1)]
void Multi(uint3 pos : SV_DispatchThreadID)
{
    result[pos.xy] = uint2(asuint(depthMulti.Load(pos.xy, 0)), stencilMulti.Load(pos.xy, 0).g);
}
