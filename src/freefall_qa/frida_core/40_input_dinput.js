/* DirectInput8 keyboard spoofing hook against system dinput8.dll (avoids proxy DLLs). */

function findSystemDInput8() {
    var mods = Process.enumerateModules();
    for (var i = 0; i < mods.length; i++) {
        var m = mods[i];
        if (m.name.toLowerCase() === 'dinput8.dll') {
            var p = m.path.toLowerCase();
            if (p.indexOf('\\system32\\') >= 0 || p.indexOf('\\syswow64\\') >= 0) {
                return m;
            }
        }
    }
    var candidates = PTR === 4
        ? ['C:\\Windows\\SysWOW64\\dinput8.dll', 'C:\\Windows\\System32\\dinput8.dll']
        : ['C:\\Windows\\System32\\dinput8.dll'];
    for (var ci = 0; ci < candidates.length; ci++) {
        try {
            return Module.load(candidates[ci]);
        } catch (e) {}
    }
    return null;
}

function initDirectInputHook() {
    try {
        var sysDi = findSystemDInput8();
        if (!sysDi) {
            state.hooks.dinputError = 'system_dinput8_not_found';
            return;
        }
        var createAddr = sysDi.findExportByName('DirectInput8Create');
        if (!createAddr || !getModuleHandleFn) {
            state.hooks.dinputError = 'DirectInput8Create_not_found';
            return;
        }
        var DirectInput8Create = new NativeFunction(
            createAddr,
            'int32',
            ['pointer', 'uint32', 'pointer', 'pointer', 'pointer'],
            ABI
        );
        var IID_IDirectInput8A = Memory.alloc(16);
        IID_IDirectInput8A.writeByteArray([
            0x30, 0x80, 0x79, 0xbf, 0x3a, 0x48, 0xa2, 0x4d,
            0xaa, 0x99, 0x5d, 0x64, 0xed, 0x36, 0x97, 0x00
        ]);
        var GUID_SysKeyboard = Memory.alloc(16);
        GUID_SysKeyboard.writeByteArray([
            0x61, 0x2b, 0x1d, 0x6f, 0xa0, 0xd5, 0xcf, 0x11,
            0xbf, 0xc7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00
        ]);
        var ppDI = Memory.alloc(PTR);
        ppDI.writePointer(ptr(0));
        var hInst = getModuleHandleFn(ptr(0));
        var hr = DirectInput8Create(hInst, 0x0800, IID_IDirectInput8A, ppDI, ptr(0));
        if (hr !== 0 || ppDI.readPointer().isNull()) {
            state.hooks.dinputError = 'DirectInput8Create_hr=0x' + (hr >>> 0).toString(16);
            return;
        }
        var pDI = ppDI.readPointer();
        var getDevStateAddr = ptr(0);
        var acquireAddr = ptr(0);
        var pDev = ptr(0);
        try {
            var diVtbl = pDI.readPointer();
            var createDeviceFn = new NativeFunction(
                diVtbl.add(3 * PTR).readPointer(),
                'int32',
                ['pointer', 'pointer', 'pointer', 'pointer'],
                ABI
            );
            var ppDev = Memory.alloc(PTR);
            ppDev.writePointer(ptr(0));
            var hrDev = createDeviceFn(pDI, GUID_SysKeyboard, ppDev, ptr(0));
            if (hrDev === 0 && !ppDev.readPointer().isNull()) {
                pDev = ppDev.readPointer();
                var devVtbl = pDev.readPointer();
                acquireAddr = devVtbl.add(7 * PTR).readPointer();
                getDevStateAddr = devVtbl.add(9 * PTR).readPointer();
            } else {
                state.hooks.dinputError = 'CreateDevice_hr=0x' + (hrDev >>> 0).toString(16);
            }
        } finally {
            if (!pDev.isNull()) {
                try {
                    var devRelVtbl = pDev.readPointer();
                    var devReleaseFn = new NativeFunction(
                        devRelVtbl.add(2 * PTR).readPointer(),
                        'uint32',
                        ['pointer'],
                        ABI
                    );
                    devReleaseFn(pDev);
                } catch (e) {}
            }
            if (!pDI.isNull()) {
                try {
                    var diRelVtbl = pDI.readPointer();
                    var diReleaseFn = new NativeFunction(
                        diRelVtbl.add(2 * PTR).readPointer(),
                        'uint32',
                        ['pointer'],
                        ABI
                    );
                    diReleaseFn(pDI);
                } catch (e) {}
            }
        }

        if (!acquireAddr.isNull()) {
            try {
                Interceptor.attach(acquireAddr, {
                    onLeave: function (retval) {
                        state.counts.diAcquireCalls += 1;
                        if (retval.toInt32() !== 0 && pruneExpired(state.activeDiks, Date.now())) {
                            retval.replace(ptr(0));
                            state.counts.diAcquireSpoofed += 1;
                        }
                    }
                });
                state.hooks.dinputAcquire = true;
            } catch (e) {}
        }

        if (getDevStateAddr.isNull()) return;
        Interceptor.attach(getDevStateAddr, {
            onEnter: function (args) {
                this.cbData = args[1].toInt32();
                this.lpvData = args[2];
            },
            onLeave: function (retval) {
                state.counts.diGetDeviceState += 1;
                var cbKey = String(this.cbData);
                state.counts.diCbDataCounts[cbKey] = (state.counts.diCbDataCounts[cbKey] || 0) + 1;
                state.counts.lastDiHr = retval.toInt32();
                if (this.cbData !== 256 || this.lpvData.isNull()) return;
                for (var ai = 0; ai < _adapters.length; ai++) {
                    if (typeof _adapters[ai].onDiPoll === 'function') {
                        try {
                            _adapters[ai].onDiPoll();
                        } catch (e) {}
                    }
                }
                var now = Date.now();
                if (!pruneExpired(state.activeDiks, now)) return;
                try {
                    if (retval.toInt32() !== 0) {
                        var zeros = new Uint8Array(256);
                        this.lpvData.writeByteArray(zeros.buffer);
                        retval.replace(ptr(0));
                    }
                    var keys = Object.keys(state.activeDiks);
                    for (var i = 0; i < keys.length; i++) {
                        var dik = parseInt(keys[i], 10);
                        if (dik >= 0 && dik < 256) {
                            var cur = this.lpvData.add(dik).readU8();
                            this.lpvData.add(dik).writeU8(cur | 0x80);
                        }
                    }
                    state.counts.diInjected += 1;
                } catch (e) {}
            }
        });
        state.hooks.dinputGetDeviceState = true;
    } catch (e) {
        state.hooks.dinputError = e.message;
    }
}
