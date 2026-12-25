/* Win32 GetAsyncKeyState and GetKeyState spoofing hooks for background key input. */

function initWin32KeyHooks() {
    var asyncAddr = getExport('user32.dll', 'GetAsyncKeyState');
    if (asyncAddr) {
        try {
            Interceptor.attach(asyncAddr, {
                onEnter: function (args) {
                    this.vk = args[0].toInt32() & 0xff;
                },
                onLeave: function (retval) {
                    var now = Date.now();
                    var exp = state.activeVks[String(this.vk)];
                    if (exp && exp > now) {
                        retval.replace(ptr(0x8001));
                        state.counts.vkInjected += 1;
                    }
                }
            });
            state.hooks.getAsyncKeyState = true;
        } catch (e) {}
    }

    var keyStateAddr = getExport('user32.dll', 'GetKeyState');
    if (keyStateAddr) {
        try {
            Interceptor.attach(keyStateAddr, {
                onEnter: function (args) {
                    this.vk = args[0].toInt32() & 0xff;
                },
                onLeave: function (retval) {
                    var now = Date.now();
                    var exp = state.activeVks[String(this.vk)];
                    if (exp && exp > now) {
                        retval.replace(ptr(0x8000));
                        state.counts.vkInjected += 1;
                    }
                }
            });
            state.hooks.getKeyState = true;
        } catch (e) {}
    }
}
