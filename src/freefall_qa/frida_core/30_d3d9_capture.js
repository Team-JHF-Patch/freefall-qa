/* Main-thread-safe D3D9 backbuffer capture helper (32-bit and 64-bit aware). */

var _capBufs = {
    ppBack: Memory.alloc(PTR),
    ppSys: Memory.alloc(PTR),
    pDesc: Memory.alloc(32),
    pLocked: Memory.alloc(PTR * 2),
    hdr: Memory.alloc(16),
    pWritten: Memory.alloc(4)
};

var _win32FileFns = null;

function ensureWin32FileFns() {
    if (_win32FileFns) return _win32FileFns;
    var pCreate = getExport('kernel32.dll', 'CreateFileW');
    var pWrite = getExport('kernel32.dll', 'WriteFile');
    var pClose = getExport('kernel32.dll', 'CloseHandle');
    if (!pCreate || !pWrite || !pClose) return null;
    _win32FileFns = {
        createFileW: new NativeFunction(
            pCreate,
            'pointer',
            ['pointer', 'uint32', 'uint32', 'pointer', 'uint32', 'uint32', 'pointer'],
            ABI
        ),
        writeFile: new NativeFunction(
            pWrite,
            'int',
            ['pointer', 'pointer', 'uint32', 'pointer', 'pointer'],
            ABI
        ),
        closeHandle: new NativeFunction(pClose, 'int', ['pointer'], ABI)
    };
    return _win32FileFns;
}

function captureBackBufferToFile(pDevice, outPath) {
    if (!pDevice || pDevice.isNull() || pDevice.compare(ptr(0x10000)) <= 0) {
        return { ok: false, error: 'invalid_device_ptr' };
    }
    var pBack = ptr(0);
    var pSys = ptr(0);
    var pSrc = ptr(0);
    var locked = false;
    var method = '';
    var pBitsOff = (PTR === 4) ? 4 : 8;
    try {
        var devVtbl = pDevice.readPointer();
        if (devVtbl.isNull()) return { ok: false, error: 'null_device_vtable' };
        var getBackBuffer = new NativeFunction(
            devVtbl.add(18 * PTR).readPointer(),
            'int32',
            ['pointer', 'uint32', 'uint32', 'uint32', 'pointer'],
            ABI
        );
        var getRenderTargetData = new NativeFunction(
            devVtbl.add(32 * PTR).readPointer(),
            'int32',
            ['pointer', 'pointer', 'pointer'],
            ABI
        );
        var createOffscreen = new NativeFunction(
            devVtbl.add(36 * PTR).readPointer(),
            'int32',
            ['pointer', 'uint32', 'uint32', 'uint32', 'uint32', 'pointer', 'pointer'],
            ABI
        );

        _capBufs.ppBack.writePointer(ptr(0));
        var hrBack = getBackBuffer(pDevice, 0, 0, 0, _capBufs.ppBack);
        pBack = _capBufs.ppBack.readPointer();
        if (hrBack !== 0 || pBack.isNull()) {
            return { ok: false, error: 'GetBackBuffer_hr=0x' + (hrBack >>> 0).toString(16) };
        }

        var surfVtbl = pBack.readPointer();
        var getDesc = new NativeFunction(
            surfVtbl.add(12 * PTR).readPointer(),
            'int32',
            ['pointer', 'pointer'],
            ABI
        );
        var hrDesc = getDesc(pBack, _capBufs.pDesc);
        if (hrDesc !== 0) {
            return { ok: false, error: 'GetDesc_hr=0x' + (hrDesc >>> 0).toString(16) };
        }
        var fmt = _capBufs.pDesc.readU32();
        var w = _capBufs.pDesc.add(0x18).readU32();
        var h = _capBufs.pDesc.add(0x1c).readU32();
        if (w === 0 || h === 0 || w > 4096 || h > 4096) {
            return { ok: false, error: 'invalid_dims:' + w + 'x' + h };
        }

        _capBufs.ppSys.writePointer(ptr(0));
        var hrCreate = createOffscreen(pDevice, w, h, fmt, 2, _capBufs.ppSys, ptr(0));
        if (hrCreate === 0 && !_capBufs.ppSys.readPointer().isNull()) {
            pSys = _capBufs.ppSys.readPointer();
            var hrRt = getRenderTargetData(pDevice, pBack, pSys);
            if (hrRt === 0) {
                pSrc = pSys;
                method = 'get_rt_data';
            }
        }
        if (pSrc.isNull()) {
            pSrc = pBack;
            method = 'direct_lock';
        }

        var srcVtbl = pSrc.readPointer();
        var lockRect = new NativeFunction(
            srcVtbl.add(13 * PTR).readPointer(),
            'int32',
            ['pointer', 'pointer', 'pointer', 'uint32'],
            ABI
        );
        var hrLock = lockRect(pSrc, _capBufs.pLocked, ptr(0), 0x10);
        if (hrLock !== 0) {
            return { ok: false, error: method + '_LockRect_hr=0x' + (hrLock >>> 0).toString(16) };
        }
        locked = true;
        var pitch = _capBufs.pLocked.readS32();
        var pBits = _capBufs.pLocked.add(pBitsOff).readPointer();
        if (pitch <= 0 || pBits.isNull()) {
            return { ok: false, error: method + '_invalid_lock_pitch=' + pitch };
        }

        _capBufs.hdr.writeU32(w);
        _capBufs.hdr.add(4).writeU32(h);
        _capBufs.hdr.add(8).writeU32(fmt);
        _capBufs.hdr.add(12).writeU32(pitch);

        var fileFns = ensureWin32FileFns();
        if (!fileFns) {
            return { ok: false, error: 'win32_file_api_missing' };
        }
        var hFile = fileFns.createFileW(
            Memory.allocUtf16String(outPath),
            0x40000000,
            0,
            ptr(0),
            2,
            0x80,
            ptr(0)
        );
        if (hFile.isNull() || hFile.equals(ptr(-1))) {
            return { ok: false, error: 'CreateFileW_failed' };
        }
        try {
            var totalBytes = pitch * h;
            _capBufs.pWritten.writeU32(0);
            var okHdr = fileFns.writeFile(hFile, _capBufs.hdr, 16, _capBufs.pWritten, ptr(0));
            if (!okHdr || _capBufs.pWritten.readU32() !== 16) {
                return { ok: false, error: 'WriteFile_hdr_failed' };
            }
            _capBufs.pWritten.writeU32(0);
            var okPx = fileFns.writeFile(hFile, pBits, totalBytes, _capBufs.pWritten, ptr(0));
            if (!okPx || _capBufs.pWritten.readU32() !== totalBytes) {
                return {
                    ok: false,
                    error: 'WriteFile_pixels_failed:' + _capBufs.pWritten.readU32() + '/' + totalBytes
                };
            }
        } finally {
            fileFns.closeHandle(hFile);
        }
        return {
            ok: true,
            error: null,
            width: w,
            height: h,
            format: fmt,
            pitch: pitch,
            method: method
        };
    } catch (e) {
        return { ok: false, error: 'exception:' + e.message };
    } finally {
        if (locked && !pSrc.isNull()) {
            try {
                var unlockVtbl = pSrc.readPointer();
                var unlockRect = new NativeFunction(
                    unlockVtbl.add(14 * PTR).readPointer(),
                    'int32',
                    ['pointer'],
                    ABI
                );
                unlockRect(pSrc);
            } catch (e) {}
        }
        if (!pSys.isNull()) {
            try {
                var sysVtbl = pSys.readPointer();
                var sysRelease = new NativeFunction(
                    sysVtbl.add(2 * PTR).readPointer(),
                    'uint32',
                    ['pointer'],
                    ABI
                );
                sysRelease(pSys);
            } catch (e) {}
        }
        if (!pBack.isNull()) {
            try {
                var backVtbl = pBack.readPointer();
                var backRelease = new NativeFunction(
                    backVtbl.add(2 * PTR).readPointer(),
                    'uint32',
                    ['pointer'],
                    ABI
                );
                backRelease(pBack);
            } catch (e) {}
        }
    }
}

function triggerPendingFrameCapture(pDevice) {
    if (!state.captureReq.pending || state.captureReq.inFlight) return;
    state.captureReq.pending = false;
    state.captureReq.inFlight = true;
    try {
        var dev = (pDevice && !pDevice.isNull()) ? pDevice : state.pDevicePtr;
        var res = captureBackBufferToFile(dev, state.captureReq.outPath);
        state.captureReq.ok = !!res.ok;
        state.captureReq.error = res.error || null;
        state.captureReq.width = res.width || 0;
        state.captureReq.height = res.height || 0;
        state.captureReq.format = res.format || 0;
        state.captureReq.pitch = res.pitch || 0;
        state.captureReq.method = res.method || '';
        state.captureReq.done = true;
        if (res.ok) {
            state.counts.d3dCaptures += 1;
        }
    } finally {
        state.captureReq.inFlight = false;
    }
}

function findSystemD3D9() {
    var mods = Process.enumerateModules();
    for (var i = 0; i < mods.length; i++) {
        var m = mods[i];
        if (m.name.toLowerCase() === 'd3d9.dll') {
            var p = m.path.toLowerCase();
            if (p.indexOf('\\system32\\') >= 0 || p.indexOf('\\syswow64\\') >= 0) {
                return m;
            }
        }
    }
    var candidates = PTR === 4
        ? ['C:\\Windows\\SysWOW64\\d3d9.dll', 'C:\\Windows\\System32\\d3d9.dll']
        : ['C:\\Windows\\System32\\d3d9.dll'];
    for (var ci = 0; ci < candidates.length; ci++) {
        try {
            return Module.load(candidates[ci]);
        } catch (e) {}
    }
    return null;
}

function initAutoD3D9PresentHook() {
    if (state.hooks.presentBefore) return;
    try {
        var sysD3d = findSystemD3D9();
        if (!sysD3d) {
            state.hooks.d3d9Error = 'system_d3d9_or_Direct3DCreate9_not_found';
            return;
        }
        var d3dCreateAddr = sysD3d.findExportByName('Direct3DCreate9');
        if (!d3dCreateAddr) {
            state.hooks.d3d9Error = 'system_d3d9_or_Direct3DCreate9_not_found';
            return;
        }
        var createWinAddr = getExport('user32.dll', 'CreateWindowExA');
        var destroyWinAddr = getExport('user32.dll', 'DestroyWindow');
        if (!createWinAddr || !destroyWinAddr || !getModuleHandleFn) {
            state.hooks.d3d9Error = 'win32_dummy_window_api_missing';
            return;
        }

        var d3dCreateFn = new NativeFunction(d3dCreateAddr, 'pointer', ['uint32'], ABI);
        var createWinFn = new NativeFunction(
            createWinAddr,
            'pointer',
            [
                'uint32', 'pointer', 'pointer', 'uint32',
                'int', 'int', 'int', 'int',
                'pointer', 'pointer', 'pointer', 'pointer'
            ],
            ABI
        );
        var destroyWinFn = new NativeFunction(destroyWinAddr, 'int', ['pointer'], ABI);

        var dummyHwnd = ptr(0);
        var pD3D = ptr(0);
        var pDev = ptr(0);
        var presentAddr = ptr(0);
        try {
            var hInst = getModuleHandleFn(ptr(0));
            dummyHwnd = createWinFn(
                0,
                Memory.allocAnsiString('STATIC'),
                Memory.allocAnsiString('ffqa_d3d9_probe'),
                0,
                0, 0, 1, 1,
                ptr(0), ptr(0), hInst, ptr(0)
            );
            if (!dummyHwnd || dummyHwnd.isNull()) {
                state.hooks.d3d9Error = 'dummy_window_create_failed';
                return;
            }
            pD3D = d3dCreateFn(32); // D3D_SDK_VERSION
            if (!pD3D || pD3D.isNull()) {
                state.hooks.d3d9Error = 'Direct3DCreate9_returned_null';
                return;
            }

            var pPP = Memory.alloc(64);
            pPP.writeByteArray(new Uint8Array(64).buffer);
            pPP.writeU32(1);            // BackBufferWidth
            pPP.add(0x04).writeU32(1);  // BackBufferHeight
            pPP.add(0x08).writeU32(0);  // BackBufferFormat = D3DFMT_UNKNOWN
            pPP.add(0x0c).writeU32(1);  // BackBufferCount
            pPP.add(0x18).writeU32(1);  // SwapEffect = D3DSWAPEFFECT_DISCARD
            var hDevWinOff = (PTR === 4) ? 0x1c : 0x20;
            var windowedOff = (PTR === 4) ? 0x20 : 0x28;
            pPP.add(hDevWinOff).writePointer(dummyHwnd);
            pPP.add(windowedOff).writeU32(1);

            var d3dVtbl = pD3D.readPointer();
            var createDeviceFn = new NativeFunction(
                d3dVtbl.add(16 * PTR).readPointer(),
                'int32',
                ['pointer', 'uint32', 'uint32', 'pointer', 'uint32', 'pointer', 'pointer'],
                ABI
            );
            var ppDev = Memory.alloc(PTR);
            ppDev.writePointer(ptr(0));
            // Try HAL first, then fall back to NULLREF when GPU creation is unavailable.
            var halHr = createDeviceFn(pD3D, 0, 1, dummyHwnd, 0x22, pPP, ppDev);
            var nullHr = halHr;
            if (halHr !== 0 || ppDev.readPointer().isNull()) {
                ppDev.writePointer(ptr(0));
                nullHr = createDeviceFn(pD3D, 0, 4, dummyHwnd, 0x22, pPP, ppDev);
            }
            if (nullHr !== 0 || ppDev.readPointer().isNull()) {
                state.hooks.d3d9Error = 'CreateDevice_hal_hr=0x' + (halHr >>> 0).toString(16)
                    + '_nullref_hr=0x' + (nullHr >>> 0).toString(16);
                return;
            }
            pDev = ppDev.readPointer();
            var devVtbl = pDev.readPointer();
            presentAddr = devVtbl.add(17 * PTR).readPointer();
        } finally {
            if (!pDev.isNull()) {
                try {
                    var devRelVtbl = pDev.readPointer();
                    var devRelease = new NativeFunction(
                        devRelVtbl.add(2 * PTR).readPointer(),
                        'uint32',
                        ['pointer'],
                        ABI
                    );
                    devRelease(pDev);
                } catch (e) {}
            }
            if (!pD3D.isNull()) {
                try {
                    var d3dRelVtbl = pD3D.readPointer();
                    var d3dRelease = new NativeFunction(
                        d3dRelVtbl.add(2 * PTR).readPointer(),
                        'uint32',
                        ['pointer'],
                        ABI
                    );
                    d3dRelease(pD3D);
                } catch (e) {}
            }
            if (dummyHwnd && !dummyHwnd.isNull()) {
                try {
                    destroyWinFn(dummyHwnd);
                } catch (e) {}
            }
        }

        if (!presentAddr || presentAddr.isNull()) {
            state.hooks.d3d9Error = 'Present_vtable_null';
            return;
        }
        Interceptor.attach(presentAddr, {
            onEnter: function (args) {
                state.counts.presentCalls += 1;
                var dev = args[0];
                if (dev && !dev.isNull()) {
                    state.pDevicePtr = dev;
                    triggerPendingFrameCapture(dev);
                }
            }
        });
        state.hooks.presentBefore = true;
        state.hooks.d3d9AutoPresent = true;
        state.hooks.d3d9Error = null;
    } catch (e) {
        state.hooks.d3d9Error = 'exception:' + e.message;
    }
}
