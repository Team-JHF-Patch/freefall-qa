/* freefall-qa Frida core header: shared state, helpers, and adapter registry. */

var PTR = Process.pointerSize;
var ABI = (PTR === 4) ? 'stdcall' : 'win64';
var WM_MOUSEMOVE = 0x0200;
var WM_LBUTTONDOWN = 0x0201;
var WM_LBUTTONUP = 0x0202;
var WM_RBUTTONDOWN = 0x0204;
var WM_RBUTTONUP = 0x0205;
var WM_KEYDOWN = 0x0100;
var WM_KEYUP = 0x0101;
var MK_LBUTTON = 0x0001;
var MK_RBUTTON = 0x0002;

var _adapters = [];
function registerAdapter(adapter) {
    if (adapter && typeof adapter === 'object') {
        _adapters.push(adapter);
    }
}

// Keep NativeCallback instances rooted so Frida GC never frees replaced hooks.
var _retainedCallbacks = [];

var state = {
    mainBase: null,
    mainSize: 0,
    hwnd: ptr(0),
    hooks: {
        setCursorPosBlocked: false,
        clipCursorBlocked: false,
        popupGuard: false,
        dinputGetDeviceState: false,
        dinputAcquire: false,
        dinputError: null,
        getAsyncKeyState: false,
        getKeyState: false,
        textDraw: false,
        presentBefore: false,
        d3d9AutoPresent: false,
        d3d9Error: null,
        getCursorPosSpoofed: false
    },
    counts: {
        lbtnDown: 0,
        rbtnDown: 0,
        setCursorPosBlocked: 0,
        clipCursorBlocked: 0,
        getCursorPosSpoofed: 0,
        wmActivateSent: 0,
        popupsSuppressed: 0,
        debugPopupsBlocked: 0,
        diGetDeviceState: 0,
        diInjected: 0,
        diCbDataCounts: {},
        lastDiHr: null,
        diAcquireCalls: 0,
        diAcquireSpoofed: 0,
        vkInjected: 0,
        textDraw: 0,
        presentCalls: 0,
        d3dCaptures: 0
    },
    pDevicePtr: ptr(0),
    captureReq: {
        pending: false,
        inFlight: false,
        seq: 0,
        outPath: '',
        done: false,
        ok: false,
        error: null,
        width: 0,
        height: 0,
        format: 0,
        pitch: 0,
        method: ''
    },
    targetMouse: {
        activeUntil: 0,
        x: (CONFIG.logicalWidth || 800) / 2.0,
        y: (CONFIG.logicalHeight || 600) / 2.0
    },
    activeDiks: {},
    activeVks: {},
    recentText: [],
    recentTextSeen: {},
    recentPopups: [],
    lastSetCursorPos: null,
    adapterState: {}
};

function findModuleLower(name) {
    var lower = String(name || '').toLowerCase();
    var mods = Process.enumerateModules();
    for (var i = 0; i < mods.length; i++) {
        if (mods[i].name.toLowerCase() === lower) {
            return mods[i];
        }
    }
    return null;
}

function getExport(modName, symName) {
    var mod = findModuleLower(modName);
    if (!mod) return null;
    try {
        return mod.findExportByName(symName);
    } catch (e) {
        return null;
    }
}

function readHex(addr, len) {
    try {
        var buf = addr.readByteArray(len);
        if (!buf) return null;
        var u8 = new Uint8Array(buf);
        var out = [];
        for (var i = 0; i < u8.length; i++) {
            var h = u8[i].toString(16);
            out.push(h.length === 1 ? '0' + h : h);
        }
        return out.join(' ');
    } catch (e) {
        return null;
    }
}

function readCStringHex(addr, maxLen) {
    try {
        var limit = maxLen || 160;
        var out = [];
        for (var i = 0; i < limit; i++) {
            var b = addr.add(i).readU8();
            if (b === 0) break;
            out.push(b < 16 ? '0' + b.toString(16) : b.toString(16));
        }
        return { hex: out.join(''), len: out.length };
    } catch (e) {
        return null;
    }
}

function readAsciiStringSafe(addr, maxLen) {
    try {
        if (!addr || addr.isNull() || addr.compare(ptr(0x10000)) <= 0) return '';
        var limit = maxLen || 256;
        var chars = [];
        for (var i = 0; i < limit; i++) {
            var b = addr.add(i).readU8();
            if (b === 0) break;
            chars.push(String.fromCharCode(b));
        }
        return chars.join('');
    } catch (e) {
        return '';
    }
}

function readUtf16StringSafe(addr, maxChars) {
    try {
        if (!addr || addr.isNull() || addr.compare(ptr(0x10000)) <= 0) return '';
        var limit = maxChars || 256;
        var chars = [];
        for (var i = 0; i < limit; i++) {
            var code = addr.add(i * 2).readU16();
            if (code === 0) break;
            chars.push(String.fromCharCode(code));
        }
        return chars.join('');
    } catch (e) {
        return '';
    }
}

function clampCoord(v, maxVal) {
    var n = Number(v);
    if (!isFinite(n) || n < 0.0) return 0.0;
    if (n > maxVal) return maxVal;
    return n;
}

function pruneExpired(mapObj, now) {
    var hasAny = false;
    var keys = Object.keys(mapObj);
    for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        if (mapObj[k] <= now) {
            delete mapObj[k];
        } else {
            hasAny = true;
        }
    }
    return hasAny;
}

function recordTextSample(hexStr, len) {
    if (!hexStr || !len) return;
    var now = Date.now();
    var lastSeen = state.recentTextSeen[hexStr] || 0;
    if ((now - lastSeen) < 1000) return;
    state.recentTextSeen[hexStr] = now;
    state.recentText.push({ t: now, hex: hexStr, len: len });
    if (state.recentText.length > 64) {
        state.recentText.shift();
    }
    var seenKeys = Object.keys(state.recentTextSeen);
    if (seenKeys.length > 256) {
        for (var ki = 0; ki < seenKeys.length; ki++) {
            var k = seenKeys[ki];
            if ((now - state.recentTextSeen[k]) > 5000) {
                delete state.recentTextSeen[k];
            }
        }
    }
}

var postMessageAddr = getExport('user32.dll', 'PostMessageA');
var postMessageFn = null;
if (postMessageAddr) {
    try {
        postMessageFn = new NativeFunction(
            postMessageAddr,
            'int',
            ['pointer', 'uint32', 'pointer', 'pointer'],
            ABI
        );
    } catch (e) {
        postMessageFn = null;
    }
}
var getModuleHandleAddr = getExport('kernel32.dll', 'GetModuleHandleA');
var getModuleHandleFn = null;
if (getModuleHandleAddr) {
    try {
        getModuleHandleFn = new NativeFunction(getModuleHandleAddr, 'pointer', ['pointer'], ABI);
    } catch (e) {
        getModuleHandleFn = null;
    }
}
var getClientRectAddr = getExport('user32.dll', 'GetClientRect');
var getClientRectFn = null;
if (getClientRectAddr) {
    try {
        getClientRectFn = new NativeFunction(getClientRectAddr, 'int', ['pointer', 'pointer'], ABI);
    } catch (e) {
        getClientRectFn = null;
    }
}
var clientToScreenAddr = getExport('user32.dll', 'ClientToScreen');
var clientToScreenFn = null;
if (clientToScreenAddr) {
    try {
        clientToScreenFn = new NativeFunction(clientToScreenAddr, 'int', ['pointer', 'pointer'], ABI);
    } catch (e) {
        clientToScreenFn = null;
    }
}
var screenToClientAddr = getExport('user32.dll', 'ScreenToClient');
var screenToClientFn = null;
if (screenToClientAddr) {
    try {
        screenToClientFn = new NativeFunction(screenToClientAddr, 'int', ['pointer', 'pointer'], ABI);
    } catch (e) {
        screenToClientFn = null;
    }
}
var _clientRectBuf = Memory.alloc(16);

function scaleLogicalToClient(tx, ty) {
    var lw = Number(CONFIG.logicalWidth || 800.0);
    var lh = Number(CONFIG.logicalHeight || 600.0);
    if (!getClientRectFn || !state.hwnd || state.hwnd.isNull() || lw <= 0 || lh <= 0) {
        return { x: tx, y: ty };
    }
    try {
        if (getClientRectFn(state.hwnd, _clientRectBuf)) {
            var cw = _clientRectBuf.add(8).readS32() - _clientRectBuf.readS32();
            var ch = _clientRectBuf.add(12).readS32() - _clientRectBuf.add(4).readS32();
            if (cw > 0 && ch > 0) {
                return { x: tx * (cw / lw), y: ty * (ch / lh) };
            }
        }
    } catch (e) {}
    return { x: tx, y: ty };
}
