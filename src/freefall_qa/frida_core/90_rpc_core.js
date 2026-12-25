/* Core initialization and unified rpc.exports merged with registered adapters. */

function _basename(pathStr) {
    return String(pathStr || '').replace(/^.*[\\/]/, '');
}

function initCore() {
    var feats = CONFIG.features || {};
    if (CONFIG.exeName) {
        var mod = findModuleLower(_basename(CONFIG.exeName));
        if (mod) {
            state.mainBase = mod.base;
            state.mainSize = mod.size;
        }
    }
    if (feats.cursorGuard && typeof initCursorSafetyHooks === 'function') {
        initCursorSafetyHooks();
    }
    if (feats.popupGuard && typeof initPopupSafetyHooks === 'function') {
        initPopupSafetyHooks();
    }
    if (feats.dinputHook && typeof initDirectInputHook === 'function') {
        initDirectInputHook();
    }
    if (feats.win32KeyHook && typeof initWin32KeyHooks === 'function') {
        initWin32KeyHooks();
    }
    for (var i = 0; i < _adapters.length; i++) {
        if (typeof _adapters[i].onInit === 'function') {
            try {
                _adapters[i].onInit();
            } catch (e) {}
        }
    }
}

initCore();

var _MODIFIER_VKS = {
    0x10: true, 0x11: true, 0x12: true,
    0xa0: true, 0xa1: true, 0xa2: true, 0xa3: true, 0xa4: true, 0xa5: true
};

var _exports = {
    setHwnd: function (hwndInt) {
        state.hwnd = ptr(hwndInt);
        return true;
    },
    status: function () {
        var out = {
            mainBase: state.mainBase ? state.mainBase.toString() : null,
            mainSize: state.mainSize,
            hwnd: state.hwnd.toString(),
            hooks: state.hooks,
            counts: state.counts,
            recentPopups: state.recentPopups
        };
        for (var i = 0; i < _adapters.length; i++) {
            if (typeof _adapters[i].getExtraStatus === 'function') {
                try {
                    var extra = _adapters[i].getExtraStatus();
                    if (extra && typeof extra === 'object') {
                        var keys = Object.keys(extra);
                        for (var ki = 0; ki < keys.length; ki++) {
                            out[keys[ki]] = extra[keys[ki]];
                        }
                    }
                } catch (e) {}
            }
        }
        return out;
    },
    moveMouse: function (x, y) {
        var tx = clampCoord(x, CONFIG.logicalWidth || 800.0);
        var ty = clampCoord(y, CONFIG.logicalHeight || 600.0);
        var pt = scaleLogicalToClient(tx, ty);
        state.targetMouse.x = tx;
        state.targetMouse.y = ty;
        state.targetMouse.activeUntil = Date.now() + 250;
        var adapterHandled = false;
        for (var i = 0; i < _adapters.length; i++) {
            if (typeof _adapters[i].onMoveMouse === 'function') {
                try {
                    if (_adapters[i].onMoveMouse(tx, ty)) adapterHandled = true;
                } catch (e) {}
            }
        }
        var posted = false;
        if (postMessageFn && !state.hwnd.isNull()) {
            var lParamVal = (((Math.round(pt.y) & 0xffff) << 16) | (Math.round(pt.x) & 0xffff)) >>> 0;
            posted = !!postMessageFn(state.hwnd, WM_MOUSEMOVE, ptr(0), ptr(lParamVal));
        }
        return {
            ok: adapterHandled || posted,
            adapterHandled: adapterHandled,
            posted: posted,
            x: tx,
            y: ty,
            clientX: Math.round(pt.x),
            clientY: Math.round(pt.y)
        };
    },
    clickMouse: function (x, y, button, holdMs) {
        var tx = clampCoord(x, CONFIG.logicalWidth || 800.0);
        var ty = clampCoord(y, CONFIG.logicalHeight || 600.0);
        var pt = scaleLogicalToClient(tx, ty);
        var isRight = String(button || 'left').toLowerCase() === 'right';
        var downMsg = isRight ? WM_RBUTTONDOWN : WM_LBUTTONDOWN;
        var upMsg = isRight ? WM_RBUTTONUP : WM_LBUTTONUP;
        var wParam = ptr(isRight ? MK_RBUTTON : MK_LBUTTON);
        var hold = Math.max(15, Math.min(500, parseInt(holdMs || 35, 10)));
        var lParamVal = (((Math.round(pt.y) & 0xffff) << 16) | (Math.round(pt.x) & 0xffff)) >>> 0;
        var lParam = ptr(lParamVal);

        state.targetMouse.x = tx;
        state.targetMouse.y = ty;
        state.targetMouse.activeUntil = Date.now() + hold + 300;
        var wroteCoords = false;
        for (var i = 0; i < _adapters.length; i++) {
            if (typeof _adapters[i].onClickMouse === 'function') {
                try {
                    if (_adapters[i].onClickMouse(tx, ty, isRight ? 'right' : 'left', hold)) {
                        wroteCoords = true;
                    }
                } catch (e) {}
            }
        }
        var route = 'none';
        var okDown = false;
        var okUp = false;
        if (postMessageFn && !state.hwnd.isNull()) {
            route = 'postmessage';
            okDown = !!postMessageFn(state.hwnd, downMsg, wParam, lParam);
            Thread.sleep(hold / 1000.0);
            for (var j = 0; j < _adapters.length; j++) {
                if (typeof _adapters[j].onMoveMouse === 'function') {
                    try {
                        _adapters[j].onMoveMouse(tx, ty);
                    } catch (e) {}
                }
            }
            okUp = !!postMessageFn(state.hwnd, upMsg, ptr(0), lParam);
        }
        return {
            ok: route !== 'none' && okDown && okUp,
            route: route,
            wroteCoords: wroteCoords,
            x: tx,
            y: ty,
            clientX: Math.round(pt.x),
            clientY: Math.round(pt.y),
            button: isRight ? 'right' : 'left'
        };
    },
    pressKey: function (dikOrList, vk, holdMs) {
        var hold = Math.max(30, Math.min(1000, parseInt(holdMs || 120, 10)));
        var exp = Date.now() + hold;
        var dikList = Array.isArray(dikOrList)
            ? dikOrList
            : (typeof dikOrList === 'number' ? [dikOrList] : []);
        for (var di = 0; di < dikList.length; di++) {
            var d = dikList[di];
            if (typeof d === 'number' && d >= 0 && d < 256) {
                state.activeDiks[String(d)] = exp;
            }
        }
        var vkList = Array.isArray(vk) ? vk : (typeof vk === 'number' ? [vk] : []);
        for (var i = 0; i < vkList.length; i++) {
            var code = vkList[i] & 0xff;
            state.activeVks[String(code)] = exp;
        }
        var posted = false;
        if (postMessageFn && !state.hwnd.isNull() && vkList.length > 0) {
            var modVks = [];
            var mainVks = [];
            for (var vi = 0; vi < vkList.length; vi++) {
                var c = vkList[vi] & 0xff;
                if (_MODIFIER_VKS[c]) {
                    if (modVks.indexOf(c) < 0) modVks.push(c);
                } else {
                    if (mainVks.indexOf(c) < 0) mainVks.push(c);
                }
            }
            var seqDown = modVks.concat(mainVks);
            posted = true;
            for (var sdi = 0; sdi < seqDown.length; sdi++) {
                if (!postMessageFn(state.hwnd, WM_KEYDOWN, ptr(seqDown[sdi]), ptr(1))) {
                    posted = false;
                }
            }
            Thread.sleep(hold / 1000.0);
            for (var sui = seqDown.length - 1; sui >= 0; sui--) {
                if (!postMessageFn(state.hwnd, WM_KEYUP, ptr(seqDown[sui]), ptr(0xc0000001))) {
                    posted = false;
                }
            }
        } else {
            Thread.sleep(hold / 1000.0);
        }
        return {
            ok: vkList.length > 0 ? posted : true,
            diks: dikList,
            vks: vkList,
            holdMs: hold,
            diInjected: state.counts.diInjected,
            vkInjected: state.counts.vkInjected
        };
    },
    ensureTextDrawHook: function () {
        var attached = false;
        var results = [];
        for (var i = 0; i < _adapters.length; i++) {
            if (typeof _adapters[i].onEnsureTextDraw === 'function') {
                try {
                    var res = _adapters[i].onEnsureTextDraw();
                    results.push(res);
                    if (res && res.attached) attached = true;
                } catch (e) {
                    results.push({ attached: false, error: e.message });
                }
            }
        }
        return { attached: attached, adapters: results };
    },
    recentTextDraw: function (limit) {
        var n = Math.max(1, Math.min(64, parseInt(limit || 32, 10)));
        return state.recentText.slice(-n);
    },
    pulseActivate: function () {
        if (!postMessageFn || state.hwnd.isNull()) {
            return { ok: false, reason: 'no_hwnd_or_postmessage' };
        }
        var ok1 = !!postMessageFn(state.hwnd, 0x001c, ptr(1), ptr(0));
        var ok2 = !!postMessageFn(state.hwnd, 0x0006, ptr(1), ptr(0));
        return { ok: ok1 && ok2 };
    },
    requestFrameCapture: function (outPath) {
        if (state.captureReq.inFlight || state.captureReq.pending) {
            return { ok: false, busy: true, seq: state.captureReq.seq };
        }
        state.captureReq.seq += 1;
        state.captureReq.outPath = String(outPath || '');
        state.captureReq.done = false;
        state.captureReq.ok = false;
        state.captureReq.error = null;
        state.captureReq.width = 0;
        state.captureReq.height = 0;
        state.captureReq.format = 0;
        state.captureReq.pitch = 0;
        state.captureReq.method = '';
        state.captureReq.pending = true;
        return { ok: true, busy: false, seq: state.captureReq.seq };
    },
    pollFrameCapture: function () {
        return {
            pending: state.captureReq.pending,
            inFlight: state.captureReq.inFlight,
            seq: state.captureReq.seq,
            outPath: state.captureReq.outPath,
            done: state.captureReq.done,
            ok: state.captureReq.ok,
            error: state.captureReq.error,
            width: state.captureReq.width,
            height: state.captureReq.height,
            format: state.captureReq.format,
            pitch: state.captureReq.pitch,
            method: state.captureReq.method
        };
    }
};

for (var _ai = 0; _ai < _adapters.length; _ai++) {
    var _extraRpc = _adapters[_ai].extraRpc;
    if (_extraRpc && typeof _extraRpc === 'object') {
        var _rkeys = Object.keys(_extraRpc);
        for (var _ri = 0; _ri < _rkeys.length; _ri++) {
            var _rk = _rkeys[_ri];
            if (typeof _extraRpc[_rk] === 'function') {
                _exports[_rk] = _extraRpc[_rk];
            }
        }
    }
}

rpc.exports = _exports;
