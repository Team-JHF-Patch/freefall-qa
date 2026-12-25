/* Suppress configured modal popups and fail closed on debug dialogs without blocking. */

function _matchesAnyPattern(haystack, patterns) {
    if (!patterns || !patterns.length) return false;
    for (var i = 0; i < patterns.length; i++) {
        var pat = String(patterns[i] || '').toLowerCase();
        if (pat && haystack.indexOf(pat) >= 0) return true;
    }
    return false;
}

function _dismissReturnCode(uType) {
    // Map MB_* button family to the safest non-destructive dismiss result.
    var kind = uType & 0x0f;
    if (kind === 0) return 1; // MB_OK -> IDOK
    if (kind === 1) return 2; // MB_OKCANCEL -> IDCANCEL
    if (kind === 2) return 5; // MB_ABORTRETRYIGNORE -> IDIGNORE
    if (kind === 3) return 2; // MB_YESNOCANCEL -> IDCANCEL
    if (kind === 4) return 7; // MB_YESNO -> IDNO
    if (kind === 5) return 2; // MB_RETRYCANCEL -> IDCANCEL
    if (kind === 6) return 2; // MB_CANCELTRYCONTINUE -> IDCANCEL
    return 1;
}

function _handlePopupDecision(capStr, txtStr, uType, suppressPatterns, blockPatterns) {
    var combined = (capStr + '\n' + txtStr).toLowerCase();
    var capLow = capStr.toLowerCase();
    if (_matchesAnyPattern(combined, suppressPatterns)) {
        state.counts.popupsSuppressed += 1;
        if (state.recentPopups.length < 16) {
            state.recentPopups.push({
                t: Date.now(),
                suppressed: true,
                caption: capStr.slice(0, 64),
                textAscii: txtStr.replace(/[^\x20-\x7e\r\n\t]/g, '?').slice(0, 180),
                uType: (uType >>> 0)
            });
        }
        return _dismissReturnCode(uType);
    }
    if (_matchesAnyPattern(capLow, blockPatterns)) {
        state.counts.debugPopupsBlocked += 1;
        if (state.recentPopups.length < 16) {
            state.recentPopups.push({
                t: Date.now(),
                suppressed: false,
                debugBlocked: true,
                caption: capStr.slice(0, 64),
                textAscii: txtStr.replace(/[^\x20-\x7e\r\n\t]/g, '?').slice(0, 240),
                uType: (uType >>> 0)
            });
        }
        return _dismissReturnCode(uType);
    }
    if (state.recentPopups.length < 16) {
        state.recentPopups.push({
            t: Date.now(),
            suppressed: false,
            caption: capStr.slice(0, 64),
            textAscii: txtStr.replace(/[^\x20-\x7e\r\n\t]/g, '?').slice(0, 180),
            uType: (uType >>> 0)
        });
    }
    return null;
}

function initPopupSafetyHooks() {
    var suppressPatterns = CONFIG.popupSuppressPatterns || [];
    var blockPatterns = CONFIG.popupBlockPatterns || [];
    var installedAny = false;

    var msgBoxAAddr = getExport('user32.dll', 'MessageBoxA');
    var msgBoxExAAddr = getExport('user32.dll', 'MessageBoxExA');
    if (msgBoxAAddr && msgBoxExAAddr) {
        try {
            // Forward unhandled dialogs to MessageBoxExA to avoid recursing into MessageBoxA.
            var msgBoxExAFn = new NativeFunction(
                msgBoxExAAddr,
                'int',
                ['pointer', 'pointer', 'pointer', 'uint32', 'uint32'],
                ABI
            );
            var msgBoxACb = new NativeCallback(function (hWnd, lpText, lpCaption, uType) {
                var capStr = readAsciiStringSafe(lpCaption, 128);
                var txtStr = readAsciiStringSafe(lpText, 512);
                var decision = _handlePopupDecision(capStr, txtStr, uType, suppressPatterns, blockPatterns);
                if (decision !== null) return decision;
                return msgBoxExAFn(hWnd, lpText, lpCaption, uType, 0);
            }, 'int', ['pointer', 'pointer', 'pointer', 'uint32'], ABI);
            _retainedCallbacks.push(msgBoxACb);
            Interceptor.replace(msgBoxAAddr, msgBoxACb);
            installedAny = true;
        } catch (e) {}
    }

    var msgBoxWAddr = getExport('user32.dll', 'MessageBoxW');
    var msgBoxExWAddr = getExport('user32.dll', 'MessageBoxExW');
    if (msgBoxWAddr && msgBoxExWAddr) {
        try {
            var msgBoxExWFn = new NativeFunction(
                msgBoxExWAddr,
                'int',
                ['pointer', 'pointer', 'pointer', 'uint32', 'uint32'],
                ABI
            );
            var msgBoxWCb = new NativeCallback(function (hWnd, lpText, lpCaption, uType) {
                var capStr = readUtf16StringSafe(lpCaption, 128);
                var txtStr = readUtf16StringSafe(lpText, 512);
                var decision = _handlePopupDecision(capStr, txtStr, uType, suppressPatterns, blockPatterns);
                if (decision !== null) return decision;
                return msgBoxExWFn(hWnd, lpText, lpCaption, uType, 0);
            }, 'int', ['pointer', 'pointer', 'pointer', 'uint32'], ABI);
            _retainedCallbacks.push(msgBoxWCb);
            Interceptor.replace(msgBoxWAddr, msgBoxWCb);
            installedAny = true;
        } catch (e) {}
    }

    if (installedAny) {
        state.hooks.popupGuard = true;
    }
}
