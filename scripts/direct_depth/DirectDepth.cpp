#include <reshade.hpp>
#include <d3d11_1.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <mutex>
#include <string>
#include "Single.h"
#include "Multi.h"

using Microsoft::WRL::ComPtr;
namespace api = reshade::api;
using Event = reshade::addon_event;

namespace {
// Shader private data follows the lifetime of the actual vertex shader.
const GUID layoutKey = {0xd473b142,0x5609,0x4007,{0xb6,0x54,0x5f,0xe7,0x40,0x4a,0x90,0x22}};
struct MatrixLayout { UINT slot, offset, columnMajor; };
struct Header {
    UINT magic = 0x31444447, width, height, rgbFormat, samples, draw, columnMajor;
    float minDepth, maxDepth, matrix[16];
};
static_assert(sizeof(Header) == 100);

void shaderCreated(api::device *dev, api::pipeline_layout, uint32_t count,
                   const api::pipeline_subobject *objects, api::pipeline pipeline) {
    if (dev->get_api() != api::device_api::d3d11) return;
    for (UINT i = 0; i < count; ++i) {
        if (objects[i].type != api::pipeline_subobject_type::vertex_shader) continue;
        auto &code = *static_cast<const api::shader_desc *>(objects[i].data);
        ComPtr<ID3D11ShaderReflection> ref;
        if (FAILED(D3DReflect(code.code, code.code_size, IID_PPV_ARGS(&ref)))) continue;
        D3D11_SHADER_INPUT_BIND_DESC binding{};
        if (FAILED(ref->GetResourceBindingDescByName("rage_matrices", &binding)) ||
            binding.Type != D3D_SIT_CBUFFER) continue;
        auto *var = ref->GetConstantBufferByName("rage_matrices")->GetVariableByName("gWorldViewProj");
        D3D11_SHADER_VARIABLE_DESC desc{};
        D3D11_SHADER_TYPE_DESC type{};
        if (FAILED(var->GetDesc(&desc)) || FAILED(var->GetType()->GetDesc(&type)) ||
            type.Type != D3D_SVT_FLOAT || type.Rows != 4 || type.Columns != 4 ||
            (type.Class != D3D_SVC_MATRIX_ROWS && type.Class != D3D_SVC_MATRIX_COLUMNS)) continue;
        MatrixLayout layout{binding.BindPoint, desc.StartOffset, type.Class == D3D_SVC_MATRIX_COLUMNS};
        reinterpret_cast<ID3D11VertexShader *>(pipeline.handle)->SetPrivateData(layoutKey, sizeof(layout), &layout);
    }
}

// The render thread owns these objects. Request/cancel only touch the mailbox.
std::atomic<api::command_list *> tracked{};
api::swapchain *chain = nullptr;
bool fourTargets = false, armed = false, secondary = false;
UINT drawCount = 0, firstCopy = 1, lastCopy = 0;
HRESULT lastResult = E_FAIL;
std::mutex mailbox;
std::wstring path;
UINT size = 0;
uint64_t requestId = 0, armedId = 0;
using CapturePredicate = UINT (*)();
CapturePredicate requestedPredicate = nullptr, framePredicate = nullptr;
bool lastDrawInCapture = false;
std::atomic<HRESULT> status{S_OK};
Header header{};
ComPtr<ID3D11Texture2D> depthCopy;
ComPtr<ID3D11Buffer> constants;
UINT matrixOffset = 0;

void bound(api::command_list *cmd, UINT count, const api::resource_view *views, api::resource_view depth) {
    if (cmd != tracked.load(std::memory_order_relaxed)) return;
    UINT colors = 0;
    for (UINT i = 0; i < count; ++i) colors += views[i].handle != 0;
    fourTargets = colors == 4 && depth.handle != 0;
}

#define CHECK_HR(call) do { const HRESULT result_ = (call); if (FAILED(result_)) return result_; } while (false)

HRESULT snapshot(ID3D11DeviceContext *ctx) {
    ComPtr<ID3D11DepthStencilView> dsv;
    ctx->OMGetRenderTargets(0, nullptr, &dsv);
    if (!dsv) return DXGI_ERROR_UNSUPPORTED;
    D3D11_DEPTH_STENCIL_VIEW_DESC view{};
    dsv->GetDesc(&view);
    if (view.Format != DXGI_FORMAT_D32_FLOAT_S8X24_UINT && view.Format != DXGI_FORMAT_D24_UNORM_S8_UINT)
        return DXGI_ERROR_UNSUPPORTED;
    ComPtr<ID3D11Resource> resource;
    ComPtr<ID3D11Texture2D> surface;
    dsv->GetResource(&resource);
    CHECK_HR(resource.As(&surface));
    D3D11_TEXTURE2D_DESC desc{};
    surface->GetDesc(&desc);
    if (desc.Width != header.width || desc.Height != header.height || desc.MipLevels != 1 || desc.ArraySize != 1)
        return DXGI_ERROR_UNSUPPORTED;
    desc.Format = view.Format == DXGI_FORMAT_D24_UNORM_S8_UINT ? DXGI_FORMAT_R24G8_TYPELESS : DXGI_FORMAT_R32G8X24_TYPELESS;
    desc.Usage = D3D11_USAGE_DEFAULT; desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    desc.CPUAccessFlags = desc.MiscFlags = 0;
    ComPtr<ID3D11Device> device;
    ctx->GetDevice(&device);
    D3D11_TEXTURE2D_DESC old{};
    if (depthCopy) depthCopy->GetDesc(&old);
    if (!depthCopy || old.Format != desc.Format || old.SampleDesc.Count != desc.SampleDesc.Count ||
        old.SampleDesc.Quality != desc.SampleDesc.Quality) {
        depthCopy.Reset();
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depthCopy));
    }
    ctx->CopyResource(depthCopy.Get(), surface.Get());
    header.samples = desc.SampleDesc.Count;

    ComPtr<ID3D11VertexShader> shader;
    ctx->VSGetShader(&shader, nullptr, nullptr);
    MatrixLayout layout{};
    UINT bytes = sizeof(layout);
    if (!shader) return E_NOINTERFACE;
    CHECK_HR(shader->GetPrivateData(layoutKey, &bytes, &layout));
    ComPtr<ID3D11Buffer> buffer;
    ComPtr<ID3D11DeviceContext1> ctx1;
    UINT first = 0, length = 0;
    if (SUCCEEDED(ctx->QueryInterface(IID_PPV_ARGS(&ctx1)))) {
        ctx1->VSGetConstantBuffers1(layout.slot, 1, &buffer, &first, &length);
        if (layout.offset + 64 > uint64_t(length) * 16) return DXGI_ERROR_UNSUPPORTED;
    } else ctx->VSGetConstantBuffers(layout.slot, 1, &buffer);
    if (!buffer) return E_NOINTERFACE;
    D3D11_BUFFER_DESC cb{}, prev{};
    buffer->GetDesc(&cb);
    if (uint64_t(first) * 16 + layout.offset + 64 > cb.ByteWidth) return DXGI_ERROR_UNSUPPORTED;
    matrixOffset = first * 16 + layout.offset;
    if (constants) constants->GetDesc(&prev);
    if (!constants || prev.ByteWidth != cb.ByteWidth) {
        constants.Reset();
        cb.BindFlags = cb.MiscFlags = cb.StructureByteStride = 0;
        cb.Usage = D3D11_USAGE_STAGING; cb.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        CHECK_HR(device->CreateBuffer(&cb, nullptr, &constants));
    }
    ctx->CopyResource(constants.Get(), buffer.Get());
    D3D11_VIEWPORT vp{};
    UINT num = 1;
    ctx->RSGetViewports(&num, &vp);
    if (!num || vp.Width != desc.Width || vp.Height != desc.Height || vp.TopLeftX || vp.TopLeftY)
        return DXGI_ERROR_UNSUPPORTED;
    header.minDepth = vp.MinDepth; header.maxDepth = vp.MaxDepth; header.columnMajor = layout.columnMajor;
    header.draw = drawCount;
    return S_OK;
}

// Predict only when to START copying. The final draw ordinal must match exactly.
// Reissue a selected draw through the native immediate context and snapshot immediately
// afterwards, before the application can clear, overwrite, or discard the attachment.
template <class Draw> bool observe(api::command_list *cmd, Draw issue) {
    if (cmd != tracked.load(std::memory_order_relaxed) || !fourTargets) return false;
    ++drawCount;
    if (!armed || drawCount < firstCopy) return false;
    auto *ctx = reinterpret_cast<ID3D11DeviceContext *>(cmd->get_native());
    issue(ctx);
    lastCopy = drawCount;
    lastDrawInCapture = !framePredicate || framePredicate() != 0;
    lastResult = snapshot(ctx);
    return true;
}
bool draw(api::command_list *cmd, UINT vertices, UINT instances, UINT start, UINT first) {
    // The callback cannot distinguish DrawAuto from an empty DrawInstanced.
    // Let the application execute the original call and reject it as a final sample.
    if (vertices == 0 && instances == 0) {
        if (cmd == tracked.load() && fourTargets) ++drawCount;
        return false;
    }
    return observe(cmd, [&](ID3D11DeviceContext *ctx) {
        if (instances == 1 && first == 0) ctx->Draw(vertices, start);
        else ctx->DrawInstanced(vertices, instances, start, first);
    });
}
bool indexed(api::command_list *cmd, UINT indices, UINT instances, UINT start, INT base, UINT first) {
    return observe(cmd, [&](ID3D11DeviceContext *ctx) {
        if (instances == 1 && first == 0) ctx->DrawIndexed(indices, start, base);
        else ctx->DrawIndexedInstanced(indices, instances, start, base, first);
    });
}
bool indirect(api::command_list *cmd, api::indirect_command type, api::resource args, uint64_t offset, UINT, UINT) {
    if (type != api::indirect_command::draw && type != api::indirect_command::draw_indexed) return false;
    return observe(cmd, [&](ID3D11DeviceContext *ctx) {
        auto *buffer = reinterpret_cast<ID3D11Buffer *>(args.handle);
        if (type == api::indirect_command::draw) ctx->DrawInstancedIndirect(buffer, UINT(offset));
        else ctx->DrawIndexedInstancedIndirect(buffer, UINT(offset));
    });
}
void executeSecondary(api::command_list *cmd, api::command_list *) {
    if (cmd == tracked.load() && armed) secondary = true;
}

HRESULT readDepth(ID3D11Device *dev, ID3D11DeviceContext *ctx, ID3D11Texture2D **staging) {
    D3D11_TEXTURE2D_DESC d{};
    depthCopy->GetDesc(&d);
    const bool wide = d.Format == DXGI_FORMAT_R32G8X24_TYPELESS;
    const bool ms = d.SampleDesc.Count > 1;
    D3D11_SHADER_RESOURCE_VIEW_DESC srv{};
    srv.ViewDimension = ms ? D3D11_SRV_DIMENSION_TEXTURE2DMS : D3D11_SRV_DIMENSION_TEXTURE2D;
    if (!ms) srv.Texture2D.MipLevels = 1;
    ComPtr<ID3D11ShaderResourceView> depth, stencil;
    srv.Format = wide ? DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS : DXGI_FORMAT_R24_UNORM_X8_TYPELESS;
    CHECK_HR(dev->CreateShaderResourceView(depthCopy.Get(), &srv, &depth));
    srv.Format = wide ? DXGI_FORMAT_X32_TYPELESS_G8X24_UINT : DXGI_FORMAT_X24_TYPELESS_G8_UINT;
    CHECK_HR(dev->CreateShaderResourceView(depthCopy.Get(), &srv, &stencil));
    d.SampleDesc = {1,0}; d.Format = DXGI_FORMAT_R32G32_UINT; d.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
    ComPtr<ID3D11Texture2D> output;
    ComPtr<ID3D11UnorderedAccessView> uav;
    CHECK_HR(dev->CreateTexture2D(&d, nullptr, &output));
    CHECK_HR(dev->CreateUnorderedAccessView(output.Get(), nullptr, &uav));
    ComPtr<ID3D11ComputeShader> shader;
    CHECK_HR(dev->CreateComputeShader(ms ? multiShader : singleShader, ms ? sizeof(multiShader) : sizeof(singleShader), nullptr, &shader));
    ComPtr<ID3D11DeviceContext> pass;
    CHECK_HR(dev->CreateDeferredContext(0, &pass));
    ID3D11ShaderResourceView *inputs[] = {depth.Get(), stencil.Get()};
    pass->CSSetShader(shader.Get(), nullptr, 0);
    pass->CSSetShaderResources(0, 2, inputs);
    pass->CSSetUnorderedAccessViews(0, 1, uav.GetAddressOf(), nullptr);
    pass->Dispatch((d.Width + 7) / 8, (d.Height + 7) / 8, 1);
    ComPtr<ID3D11CommandList> commands;
    CHECK_HR(pass->FinishCommandList(FALSE, &commands));
    ctx->ExecuteCommandList(commands.Get(), TRUE); // restore the game's entire immediate-context state
    d.BindFlags = 0; d.Usage = D3D11_USAGE_STAGING; d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(dev->CreateTexture2D(&d, nullptr, staging));
    ctx->CopyResource(*staging, output.Get());
    return S_OK;
}

HRESULT saveRows(FILE *out, ID3D11DeviceContext *ctx, ID3D11Texture2D *tex, UINT rowBytes) {
    D3D11_MAPPED_SUBRESOURCE map{};
    CHECK_HR(ctx->Map(tex, 0, D3D11_MAP_READ, 0, &map));
    bool ok = rowBytes <= map.RowPitch;
    for (UINT y = 0; ok && y < header.height; ++y)
        ok = fwrite(static_cast<const BYTE *>(map.pData) + size_t(y) * map.RowPitch, 1, rowBytes, out) == rowBytes;
    ctx->Unmap(tex, 0);
    return ok ? S_OK : HRESULT_FROM_WIN32(ERROR_WRITE_FAULT);
}
HRESULT finish(ID3D11DeviceContext *ctx, ID3D11Texture2D *back) {
    if (secondary || !drawCount || lastCopy != drawCount || !lastDrawInCapture) return HRESULT_FROM_WIN32(ERROR_RETRY);
    CHECK_HR(lastResult);
    D3D11_TEXTURE2D_DESC desc{};
    back->GetDesc(&desc);
    switch (desc.Format) {
        case DXGI_FORMAT_R8G8B8A8_UNORM: case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
        case DXGI_FORMAT_B8G8R8A8_UNORM: case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
        case DXGI_FORMAT_B8G8R8X8_UNORM: case DXGI_FORMAT_B8G8R8X8_UNORM_SRGB: break;
        default: return DXGI_ERROR_UNSUPPORTED;
    }
    if (desc.Width != header.width || desc.Height != header.height || desc.SampleDesc.Count != 1) return DXGI_ERROR_UNSUPPORTED;
    ComPtr<ID3D11Device> dev;
    ctx->GetDevice(&dev);
    header.rgbFormat = desc.Format;
    ComPtr<ID3D11Texture2D> rgb, packed;
    desc.BindFlags = desc.MiscFlags = 0; desc.Usage = D3D11_USAGE_STAGING; desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(dev->CreateTexture2D(&desc, nullptr, &rgb));
    ctx->CopyResource(rgb.Get(), back);
    CHECK_HR(readDepth(dev.Get(), ctx, &packed));
    D3D11_MAPPED_SUBRESOURCE map{};
    CHECK_HR(ctx->Map(constants.Get(), 0, D3D11_MAP_READ, 0, &map));
    memcpy(header.matrix, static_cast<const BYTE *>(map.pData) + matrixOffset, sizeof(header.matrix));
    ctx->Unmap(constants.Get(), 0);
    FILE *out = nullptr;
    if (_wfopen_s(&out, path.c_str(), L"wb")) return HRESULT_FROM_WIN32(ERROR_OPEN_FAILED);
    HRESULT hr = fwrite(&header, sizeof(header), 1, out) == 1 ? S_OK : HRESULT_FROM_WIN32(ERROR_WRITE_FAULT);
    if (SUCCEEDED(hr)) hr = saveRows(out, ctx, rgb.Get(), header.width * 4);
    if (SUCCEEDED(hr)) hr = saveRows(out, ctx, packed.Get(), header.width * 8);
    if (fclose(out)) hr = HRESULT_FROM_WIN32(ERROR_WRITE_FAULT);
    return hr;
}
void present(api::command_queue *queue, api::swapchain *swap, const api::rect *, const api::rect *, UINT, const api::rect *) {
    if (queue->get_device()->get_api() != api::device_api::d3d11) return;
    auto *cmd = queue->get_immediate_command_list();
    if (chain && chain != swap) return;
    chain = swap; tracked.store(cmd);
    std::lock_guard<std::mutex> guard(mailbox);
    if (armed && status == E_PENDING && armedId == requestId) {
        auto *back = reinterpret_cast<ID3D11Texture2D *>(swap->get_current_back_buffer().handle);
        auto *ctx = reinterpret_cast<ID3D11DeviceContext *>(cmd->get_native());
        status = back ? finish(ctx, back) : E_UNEXPECTED;
    }
    armed = status == E_PENDING;
    armedId = requestId;
    framePredicate = armed ? requestedPredicate : nullptr;
    header = Header{}; header.width = header.height = size;
    const UINT margin = 4 + drawCount / 10;
    firstCopy = drawCount > margin ? drawCount - margin : 1;
    drawCount = lastCopy = 0; secondary = false; lastResult = E_FAIL;
    depthCopy.Reset(); constants.Reset();
}
void destroySwap(api::swapchain *swap, bool) {
    if (swap != chain) return;
    std::lock_guard<std::mutex> guard(mailbox);
    if (status == E_PENDING) status = DXGI_ERROR_DEVICE_RESET;
    tracked.store(nullptr); chain = nullptr; armed = fourTargets = false;
    depthCopy.Reset(); constants.Reset(); drawCount = 0;
}
}

extern "C" __declspec(dllexport) HRESULT RequestDirectDepth(const wchar_t *file, UINT resolution, CapturePredicate paired) {
    if (!file || !*file || !resolution || resolution > D3D11_REQ_TEXTURE2D_U_OR_V_DIMENSION) return E_INVALIDARG;
    std::lock_guard<std::mutex> guard(mailbox);
    if (!tracked.load()) return HRESULT_FROM_WIN32(ERROR_NOT_READY);
    if (status == E_PENDING) return HRESULT_FROM_WIN32(ERROR_BUSY);
    try { path = file; } catch (...) { return E_OUTOFMEMORY; }
    size = resolution; requestedPredicate = paired; ++requestId; status = E_PENDING; return S_OK;
}
extern "C" __declspec(dllexport) HRESULT DirectDepthStatus() { return status.load(); }
extern "C" __declspec(dllexport) void CancelDirectDepth() {
    std::lock_guard<std::mutex> guard(mailbox);
    if (status == E_PENDING) status = E_ABORT;
}
BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        if (!reshade::register_addon(module)) return FALSE;
        reshade::register_event<Event::init_pipeline>(shaderCreated);
        reshade::register_event<Event::bind_render_targets_and_depth_stencil>(bound);
        reshade::register_event<Event::draw>(draw);
        reshade::register_event<Event::draw_indexed>(indexed);
        reshade::register_event<Event::draw_or_dispatch_indirect>(indirect);
        reshade::register_event<Event::execute_secondary_command_list>(executeSecondary);
        reshade::register_event<Event::present>(present);
        reshade::register_event<Event::destroy_swapchain>(destroySwap);
    } else if (reason == DLL_PROCESS_DETACH) reshade::unregister_addon(module);
    return TRUE;
}
