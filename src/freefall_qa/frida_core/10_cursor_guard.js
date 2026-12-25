/* Prevent background targets from hijacking or clipping the host cursor. */

function initCursorSafetyHooks() {
    var setCursorPosAddr = getExport('user32.dll', 'SetCursorPos');
    if (setCursorPosAddr) {
        try {
            var setCursorPosCb = new NativeCallback(function (_x, _y) {
                state.counts.setCursorPosBlocked += 1;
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
}
