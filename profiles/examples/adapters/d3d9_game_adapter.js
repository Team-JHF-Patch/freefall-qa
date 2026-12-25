/* Generic Direct3D 9 Frida adapter example for freefall-qa.
 *
 * Demonstrates all registerAdapter slots without shipping any title-specific offsets.
 * Supply real project-local RVAs via [frida.extra_config] in a private profile copy.
 */

(function () {
    var extra = CONFIG.extra || {};
    var RVA_RENDER = Number(extra.render_rva || 0);
    var RVA_TEXT_HOOK = Number(extra.text_hook_rva || 0);
    var TEXT_HOOK_POST_OFFSET = (extra.text_hook_post_offset !== undefined && extra.text_hook_post_offset !== null)
        ? Number(extra.text_hook_post_offset)
        : 6;
    var RVA_MOUSE_STATE_PTR = Number(extra.mouse_state_ptr_rva || 0);
    var MOUSE_X_OFF = Number(extra.mouse_x_offset || 0);
    var MOUSE_Y_OFF = Number(extra.mouse_y_offset || 0);
    var MOUSE_MOVED_OFF = Number(extra.mouse_moved_offset || 0);

    var adapterState = {
        cachedMousePtr: ptr(0),
        hooks: {
            renderAttached: false,
            textHookReason: 'not_configured',
            textHookPostBytes: null
        },
        counts: {
            renderCalls: 0,
            sceneActionsQueued: 0
        },
        pendingSceneAction: null
    };
    state.adapterState.d3d9Sample = adapterState;

    function readMousePtr() {
        if (!RVA_MOUSE_STATE_PTR || !state.mainBase) {
            return adapterState.cachedMousePtr;
        }
        try {
            var pm = state.mainBase.add(RVA_MOUSE_STATE_PTR).readPointer();
            if (!pm.isNull() && pm.compare(ptr(0x10000)) > 0) {
                adapterState.cachedMousePtr = pm;
                return pm;
            }
        } catch (e) {}
        return adapterState.cachedMousePtr;
    }

    function writeMouseCoords(x, y) {
        if (!RVA_MOUSE_STATE_PTR || (MOUSE_X_OFF === 0 && MOUSE_Y_OFF === 0 && MOUSE_MOVED_OFF === 0)) {
            return false;
        }
        var pm = readMousePtr();
        if (!pm || pm.isNull() || pm.compare(ptr(0x10000)) <= 0) return false;
        try {
            pm.add(MOUSE_X_OFF).writeFloat(x);
            pm.add(MOUSE_Y_OFF).writeFloat(y);
            pm.add(MOUSE_MOVED_OFF).writeU32(1);
            return true;
        } catch (e) {
            return false;
        }
    }

    function attachTextHookIfReady() {
        if (state.hooks.textDraw) return true;
        if (!RVA_TEXT_HOOK) {
            adapterState.hooks.textHookReason = 'not_configured';
            return false;
        }
        if (!state.mainBase) {
            adapterState.hooks.textHookReason = 'main_base_missing';
            return false;
        }
        // Attach past any existing inline hook prologue (e.g., +6 bytes owned by a proxy DLL).
        var pEntry = state.mainBase.add(RVA_TEXT_HOOK);
        var entryHex = readHex(pEntry, 6);
        if (!entryHex) {
            adapterState.hooks.textHookReason = 'entry_unreadable';
            return false;
        }
        var pPost = state.mainBase.add(RVA_TEXT_HOOK + TEXT_HOOK_POST_OFFSET);
        var postHex = readHex(pPost, 8);
        adapterState.hooks.textHookPostBytes = postHex;
        if (!postHex) {
            adapterState.hooks.textHookReason = 'post_prologue_unreadable';
            return false;
        }
        try {
            Interceptor.attach(pPost, {
                onEnter: function () {
                    state.counts.textDraw += 1;
                    try {
                        // Adjust argument extraction to match the target calling convention.
                        var strPtr = this.context.ebp
                            ? this.context.ebp.add(PTR * 2).readPointer()
                            : ptr(0);
                        if (!strPtr.isNull() && strPtr.compare(ptr(0x10000)) > 0) {
                            var res = readCStringHex(strPtr, 160);
                            if (res && res.len > 0) {
                                recordTextSample(res.hex, res.len);
                            }
                        }
                    } catch (e) {}
                }
            });
            state.hooks.textDraw = true;
            adapterState.hooks.textHookReason = entryHex.indexOf('e9') === 0
                ? 'attached_post_inline_hook'
                : 'attached_post_prologue';
            return true;
        } catch (e) {
            adapterState.hooks.textHookReason = 'attach_err:' + e.message;
            return false;
        }
    }

    function attachRenderHookIfReady() {
        if (!RVA_RENDER || !state.mainBase) return;
        try {
            Interceptor.attach(state.mainBase.add(RVA_RENDER), {
                onEnter: function () {
                    adapterState.counts.renderCalls += 1;
                    // Populate state.pDevicePtr here using your target's renderer layout.
                },
                onLeave: function () {
                    if (typeof triggerPendingFrameCapture === 'function') {
                        triggerPendingFrameCapture(state.pDevicePtr);
                    }
                }
            });
            adapterState.hooks.renderAttached = true;
            // Enable state.hooks.presentBefore only after state.pDevicePtr is populated.
        } catch (e) {}
    }

    registerAdapter({
        name: 'd3d9_sample',
        onInit: function () {
            attachRenderHookIfReady();
            attachTextHookIfReady();
        },
        onMoveMouse: function (x, y) {
            return writeMouseCoords(x, y);
        },
        onClickMouse: function (x, y) {
            return writeMouseCoords(x, y);
        },
        onDiPoll: function () {
            if (!adapterState.pendingSceneAction) return;
            // Consume queued main-thread-only target actions here.
            adapterState.pendingSceneAction = null;
        },
        onEnsureTextDraw: function () {
            var attached = attachTextHookIfReady();
            return {
                attached: attached,
                reason: adapterState.hooks.textHookReason,
                postBytes: adapterState.hooks.textHookPostBytes
            };
        },
        getExtraStatus: function () {
            return {
                adapterHooks: adapterState.hooks,
                adapterCounts: adapterState.counts,
                pendingSceneAction: adapterState.pendingSceneAction
            };
        },
        extraRpc: {
            triggerSceneAction: function (actionName) {
                var clean = String(actionName || '').trim();
                if (!clean) {
                    return { ok: false, error: 'empty_action_name' };
                }
                adapterState.pendingSceneAction = clean;
                adapterState.counts.sceneActionsQueued += 1;
                return { ok: true, queued: clean };
            }
        }
    });
})();
