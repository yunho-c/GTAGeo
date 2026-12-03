#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <wrl/client.h>
#include <atomic>
#include <cstdio>
#include <string>

using Microsoft::WRL::ComPtr;
using PresentCallback = void (*)(void*);
__declspec(dllimport) void presentCallbackRegister(PresentCallback);
__declspec(dllimport) void presentCallbackUnregister(PresentCallback);

namespace {
    SRWLOCK lock = SRWLOCK_INIT;
    std::atomic<HRESULT> status{S_OK};
    std::wstring tempPath;
    UINT expectedSize = 0;
    bool waitOnePresent = false;

    HRESULT capture(IDXGISwapChain* swap) {
        ComPtr<ID3D11Texture2D> buffer;
        HRESULT hr = swap->GetBuffer(0, IID_PPV_ARGS(&buffer));
        if (FAILED(hr)) return hr;
        D3D11_TEXTURE2D_DESC desc{};
        buffer->GetDesc(&desc);
        if (desc.Width != expectedSize || desc.Height != expectedSize) return E_INVALIDARG;
        // The high byte is ignored. Python converts RGBA or BGRA to RGB explicitly.
        const DXGI_FORMAT format = desc.Format;
        if (format != DXGI_FORMAT_R8G8B8A8_UNORM && format != DXGI_FORMAT_R8G8B8A8_UNORM_SRGB &&
            format != DXGI_FORMAT_B8G8R8A8_UNORM && format != DXGI_FORMAT_B8G8R8A8_UNORM_SRGB &&
            format != DXGI_FORMAT_B8G8R8X8_UNORM && format != DXGI_FORMAT_B8G8R8X8_UNORM_SRGB)
            return DXGI_ERROR_UNSUPPORTED;
        ComPtr<ID3D11Device> device;
        buffer->GetDevice(&device);
        ComPtr<ID3D11DeviceContext> context;
        device->GetImmediateContext(&context);
        desc.BindFlags = 0;
        desc.MiscFlags = 0;
        desc.CPUAccessFlags = 0;
        if (desc.SampleDesc.Count > 1) {
            desc.SampleDesc = {1, 0};
            desc.Usage = D3D11_USAGE_DEFAULT;
            ComPtr<ID3D11Texture2D> resolved;
            hr = device->CreateTexture2D(&desc, nullptr, &resolved);
            if (FAILED(hr)) return hr;
            context->ResolveSubresource(resolved.Get(), 0, buffer.Get(), 0, format);
            buffer = resolved;
        }
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ComPtr<ID3D11Texture2D> staging;
        hr = device->CreateTexture2D(&desc, nullptr, &staging);
        if (FAILED(hr)) return hr;
        context->CopyResource(staging.Get(), buffer.Get());
        D3D11_MAPPED_SUBRESOURCE map{};
        hr = context->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &map);
        if (FAILED(hr)) return hr;
        FILE* file = nullptr;
        bool ok = _wfopen_s(&file, tempPath.c_str(), L"wb") == 0;
        if (file) {
            const UINT header[] = {desc.Width, desc.Height, static_cast<UINT>(format)};
            ok = fwrite(header, sizeof(header), 1, file) == 1;
            const auto pixels = static_cast<const BYTE*>(map.pData);
            for (UINT y = 0; ok && y < desc.Height; ++y)
                ok = fwrite(pixels + size_t(y) * map.RowPitch, size_t(desc.Width) * 4, 1, file) == 1;
            if (fclose(file) != 0) ok = false;
        }
        context->Unmap(staging.Get(), 0);
        return ok ? S_OK : HRESULT_FROM_WIN32(ERROR_WRITE_FAULT);
    }

    void onPresent(void* swap) {
        if (status.load() != E_PENDING) return;
        AcquireSRWLockExclusive(&lock);
        if (status.load() == E_PENDING) {
            // TriggerCapture records the frame between the first and second Present after a request.
            if (waitOnePresent) waitOnePresent = false;
            else status.store(capture(static_cast<IDXGISwapChain*>(swap)));
        }
        ReleaseSRWLockExclusive(&lock);
    }
}

extern "C" __declspec(dllexport) HRESULT RequestDirectRgb(const wchar_t* path, UINT size) {
    if (!path || !*path || !size) return E_INVALIDARG;
    AcquireSRWLockExclusive(&lock);
    HRESULT result = HRESULT_FROM_WIN32(ERROR_BUSY);
    if (status.load() != E_PENDING) {
        try {
            tempPath = path;
            expectedSize = size;
            waitOnePresent = true;
            status.store(E_PENDING);
            result = S_OK;
        } catch (...) { result = E_OUTOFMEMORY; }
    }
    ReleaseSRWLockExclusive(&lock);
    return result;
}

extern "C" __declspec(dllexport) HRESULT DirectRgbStatus() { return status.load(); }

extern "C" __declspec(dllexport) void CancelDirectRgb() {
    AcquireSRWLockExclusive(&lock);
    if (status.load() == E_PENDING) status.store(E_ABORT);
    ReleaseSRWLockExclusive(&lock);
}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) presentCallbackRegister(onPresent);
    if (reason == DLL_PROCESS_DETACH) presentCallbackUnregister(onPresent);
    return TRUE;
}
