/* Prevent background targets from hijacking or clipping the host cursor. */

function initCursorSafetyHooks() {
    var _s2cBuf = Memory.alloc(8);
    var setCursorPosAddr = getExport('user32.dll', 'SetCursorPos');
    if (setCursorPosAddr) {
        try {
            var setCursorPosCb = new NativeCallback(function (sx, sy) {
                state.counts.setCursorPosBlocked += 1;
                var rec = { screenX: sx, screenY: sy, clientX: null, clientY: null };
                if (state.hwnd && !state.hwnd.isNull() && screenToClientFn) {
                    try {
                        _s2cBuf.writeS32(sx);
                        _s2cBuf.add(4).writeS32(sy);
                        if (screenToClientFn(state.hwnd, _s2cBuf)) {
                            rec.clientX = _s2cBuf.readS32();
                            rec.clientY = _s2cBuf.add(4).readS32();
                        }
                    } catch (e) {}
                }
                state.lastSetCursorPos = rec;
                return 1;
            }, 'int', ['int', 'int'], ABI);
            _retainedCallbacks.push(setCursorPosCb);
            Interceptor.replace(setCursorPosAddr, setCursorPosCb);
            state.hooks.setCursorPosBlocked = true;
        } catch (e) {}
    }

    var clipCursorAddr = getExport('user32.dll', 'ClipCursor');
    if (clipCursorAddr) {
        try {
            var clipCursorCb = new NativeCallback(function (_rectPtr) {
                state.counts.clipCursorBlocked += 1;
                return 1;
            }, 'int', ['pointer'], ABI);
            _retainedCallbacks.push(clipCursorCb);
            Interceptor.replace(clipCursorAddr, clipCursorCb);
            state.hooks.clipCursorBlocked = true;
        } catch (e) {}
    }

    var _spoofPtBuf = Memory.alloc(8);
    var getCursorPosAddr = getExport('user32.dll', 'GetCursorPos');
    if (getCursorPosAddr) {
        try {
            Interceptor.attach(getCursorPosAddr, {
                onEnter: function (args) {
                    this.lpPoint = args[0];
                },
                onLeave: function (retval) {
                    if (retval.toInt32() === 0 || !this.lpPoint || this.lpPoint.isNull()) return;
                    if (Date.now() >= state.targetMouse.activeUntil) return;
                    if (!state.hwnd || state.hwnd.isNull() || !clientToScreenFn) return;
                    try {
                        var pt = scaleLogicalToClient(state.targetMouse.x, state.targetMouse.y);
                        _spoofPtBuf.writeS32(Math.round(pt.x));
                        _spoofPtBuf.add(4).writeS32(Math.round(pt.y));
                        if (clientToScreenFn(state.hwnd, _spoofPtBuf)) {
                            this.lpPoint.writeS32(_spoofPtBuf.readS32());
                            this.lpPoint.add(4).writeS32(_spoofPtBuf.add(4).readS32());
                            state.counts.getCursorPosSpoofed += 1;
                        }
                    } catch (e) {}
                }
            });
            state.hooks.getCursorPosSpoofed = true;
        } catch (e) {}
    }
}
