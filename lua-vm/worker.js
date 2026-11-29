(() => {
    'use strict';

    const SOURCE_BYTES = 65536;
    const BOOTSTRAP_BYTES = 131072;
    const RESPONSE_BYTES = 131072;
    const MAX_DEPTH = 16;
    const MAX_NODES = 8192;
    const MAX_PENDING = 64;
    const MAX_REQUESTS = 8192;
    const RPC_TIMEOUT_MS = 3000;
    const OUTPUT_BYTES = 65536;
    const OUTPUT_LINES = 256;
    const LINE_BYTES = 4096;
    const encoder = new TextEncoder();
    const decoder = new TextDecoder();
    const pending = new Map();
    const waits = new Map();
    const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
    let started = false;
    let finished = false;
    let job = null;
    let requestId = 0;
    let waitId = 0;
    let outputBytes = 0;
    let outputLines = 0;

    function plainObject(value) {
        if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
        const prototype = Object.getPrototypeOf(value);
        return prototype === Object.prototype || prototype === null;
    }

    function boundedString(value, bytes, allowEmpty = true) {
        return typeof value === 'string' && (allowEmpty || value.length > 0)
            && value.length <= bytes && encoder.encode(value).length <= bytes;
    }

    function truncate(text, limit) {
        const bytes = encoder.encode(text.slice(0, limit));
        if (bytes.length <= limit) return { text: decoder.decode(bytes), bytes: bytes.length };
        let end = limit;
        while (end > 0 && (bytes[end] & 0xc0) === 0x80) end -= 1;
        return { text: decoder.decode(bytes.subarray(0, end)), bytes: end };
    }

    function errorText(error) {
        const message = error instanceof Error ? error.message : String(error);
        return truncate(message || 'Luau execution failed', LINE_BYTES).text;
    }

    function output(kind, text) {
        if (finished || outputBytes >= OUTPUT_BYTES || outputLines >= OUTPUT_LINES) return;
        if (typeof text !== 'string') return;
        let start = 0;
        while (outputBytes < OUTPUT_BYTES && outputLines < OUTPUT_LINES) {
            let end = text.indexOf('\n', start);
            const carriage = text.indexOf('\r', start);
            if (carriage !== -1 && (end === -1 || carriage < end)) end = carriage;
            const stop = end === -1 ? text.length : end;
            const line = truncate(text.slice(start, Math.min(stop, start + LINE_BYTES)),
                Math.min(LINE_BYTES, OUTPUT_BYTES - outputBytes));
            self.postMessage({ type: 'output', job, kind, text: line.text });
            outputBytes += line.bytes;
            outputLines += 1;
            if (end === -1) break;
            start = end + (text[end] === '\r' && text[end + 1] === '\n' ? 2 : 1);
        }
    }

    // Only this literal grammar is accepted by the bootstrap response decoder.
    function luaLiteral(value) {
        const parts = [];
        const ancestors = new Set();
        let bytes = 0;
        let nodes = 0;
        function append(part) {
            bytes += part.length;
            if (bytes > RESPONSE_BYTES) throw new Error('External response exceeds 128 KiB');
            parts.push(part);
        }
        function quote(text) {
            if (text.length > SOURCE_BYTES) throw new Error('External response string is too large');
            append('"');
            for (const byte of encoder.encode(text)) {
                if (byte === 34) append('\\"');
                else if (byte === 92) append('\\\\');
                else if (byte < 32 || byte > 126) append('\\' + String(byte).padStart(3, '0'));
                else append(String.fromCharCode(byte));
            }
            append('"');
        }
        function visit(item, depth) {
            nodes += 1;
            if (depth > MAX_DEPTH || nodes > MAX_NODES) throw new Error('External response is too complex');
            if (item === null) append('nil');
            else if (typeof item === 'boolean') append(item ? 'true' : 'false');
            else if (typeof item === 'number') {
                if (!Number.isFinite(item)) throw new Error('External response contains a non-finite number');
                append(Object.is(item, -0) ? '-0' : String(item));
            } else if (typeof item === 'string') quote(item);
            else {
                if ((!Array.isArray(item) && !plainObject(item)) || ancestors.has(item)) {
                    throw new Error('External response must contain plain JSON only');
                }
                ancestors.add(item);
                const keys = Object.keys(item);
                if (keys.length > MAX_NODES || (Array.isArray(item) && keys.length !== item.length)) {
                    throw new Error('External response contains an invalid array or too many fields');
                }
                if (Object.getOwnPropertySymbols(item).length) throw new Error('External response contains a symbol');
                append('{');
                for (let index = 0; index < keys.length; index += 1) {
                    nodes += 1;
                    if (depth + 1 > MAX_DEPTH || nodes > MAX_NODES) throw new Error('External response is too complex');
                    const key = keys[index];
                    const descriptor = Object.getOwnPropertyDescriptor(item, key);
                    if (!descriptor || !own(descriptor, 'value')) throw new Error('External response contains an accessor');
                    if (index) append(',');
                    append('[');
                    if (Array.isArray(item)) {
                        if (key !== String(index)) throw new Error('External response contains a non-JSON array');
                        append(String(index + 1));
                    } else quote(key);
                    append(']=');
                    visit(descriptor.value, depth + 1);
                }
                append('}');
                ancestors.delete(item);
            }
        }
        append('return ');
        visit(value, 0);
        return parts.join('');
    }

    function failure(message) {
        return luaLiteral({ ok: false, value: null, error: truncate(String(message), LINE_BYTES).text });
    }

    function responseLiteral(result) {
        if (!plainObject(result) || typeof result.ok !== 'boolean'
            || (own(result, 'error') && typeof result.error !== 'string')) {
            throw new Error('Invalid external RPC response');
        }
        return luaLiteral({
            ok: result.ok,
            value: own(result, 'value') ? result.value : null,
            ...(own(result, 'error') ? { error: result.error } : {}),
        });
    }

    function validateCall(op, ref, key, args) {
        if (typeof op !== 'string' || !['root', 'get', 'set', 'children', 'find', 'service', 'parent'].includes(op)) {
            throw new Error('Unsupported external operation');
        }
        if (!Number.isSafeInteger(ref) || ref < (op === 'root' ? 0 : 1)
            || (op === 'root' && ref !== 0)) throw new Error('Invalid instance reference');
        if (!boundedString(key, 256)) throw new Error('Invalid external property or name');
        if (args.some(value => value !== null && typeof value !== 'string'
            && typeof value !== 'boolean' && !(typeof value === 'number' && Number.isFinite(value)))) {
            throw new Error('External arguments must be finite primitives');
        }
        if (args.some(value => typeof value === 'string' && !boundedString(value, 4096))) {
            throw new Error('External string argument is too large');
        }
        if (op === 'root') {
            if (!['game', 'workspace'].includes(key) || args.length) throw new Error('Invalid root operation');
        } else if (op === 'children' || op === 'parent') {
            if (key !== '' || args.length) throw new Error('Invalid traversal operation');
        } else if (op === 'find') {
            if (!key || args.length !== 1 || typeof args[0] !== 'boolean') throw new Error('Invalid find operation');
        } else if (op === 'set') {
            if (!key || !(args.length === 1 || (args.length === 3
                && args.every(value => typeof value === 'number' && Number.isFinite(value))))) {
                throw new Error('Writes require one scalar or three finite numeric components');
            }
        } else if (!key || args.length) throw new Error('Invalid property or service operation');
        return { op, ref, key, args };
    }

    async function rpc(op, ref, key, ...args) {
        try {
            if (finished) return failure('Luau run has ended');
            const call = validateCall(op, ref, key, args);
            if (pending.size >= MAX_PENDING) return failure('Too many pending external requests');
            if (requestId >= MAX_REQUESTS) return failure('External request limit exceeded');
            const request = ++requestId;
            return await new Promise(resolve => {
                const timer = setTimeout(() => {
                    pending.delete(request);
                    resolve(failure('External request timed out after 3 seconds'));
                }, RPC_TIMEOUT_MS);
                pending.set(request, { resolve, timer });
                try {
                    self.postMessage({ type: 'rpc', job, request, call });
                } catch (error) {
                    clearTimeout(timer);
                    pending.delete(request);
                    resolve(failure(errorText(error)));
                }
            });
        } catch (error) {
            return failure(errorText(error));
        }
    }

    async function wait(seconds) {
        if (finished || typeof seconds !== 'number' || !Number.isFinite(seconds)
            || seconds < 0 || seconds > 1 || waits.size >= MAX_PENDING) return -1;
        return await new Promise(resolve => {
            const id = ++waitId;
            const start = performance.now();
            const timer = setTimeout(() => {
                waits.delete(id);
                resolve((performance.now() - start) / 1000);
            }, seconds * 1000);
            waits.set(id, { timer, resolve });
        });
    }

    function settle() {
        finished = true;
        for (const item of pending.values()) {
            clearTimeout(item.timer);
            item.resolve(failure('Luau run has ended'));
        }
        pending.clear();
        for (const item of waits.values()) {
            clearTimeout(item.timer);
            item.resolve(-1);
        }
        waits.clear();
    }

    async function run(message) {
        let state = null;
        let error = null;
        try {
            if (typeof message.job !== 'string' || !/^[a-fA-F0-9]{32}$/.test(message.job)) {
                throw new Error('Invalid Luau job identifier');
            }
            job = message.job;
            if (!boundedString(message.source, SOURCE_BYTES)) throw new Error('Luau source exceeds 64 KiB or is not a string');
            if (!boundedString(message.bootstrap, BOOTSTRAP_BYTES, false)) throw new Error('Invalid Luau bootstrap');
            state = await LuauState.createAsync({
                print: text => output('print', text),
                warn: text => output('warn', text),
                __syntax_rpc: rpc,
                __syntax_wait: wait,
            });
            const setup = state.loadstring(message.bootstrap, '=syntax-bootstrap', true);
            const values = await setup();
            if (!Array.isArray(values) || values.length !== 1 || typeof values[0] !== 'function') {
                throw new Error('Luau bootstrap did not return a sandbox runner');
            }
            // Nil assignments inside Luau cannot erase the runtime's fallback globals.
            for (const name of ['__syntax_rpc', '__syntax_wait', 'print', 'warn']) {
                if (!state.env.set(name, null, true)) throw new Error('Unable to hide a host callback');
            }
            const chunk = state.loadstring(message.source, '=syntax-script', true);
            await values[0](chunk);
        } catch (caught) {
            error = errorText(caught);
        } finally {
            settle();
            if (state) {
                try {
                    state.destroy();
                } catch (caught) {
                    error = error || errorText(caught);
                }
            }
        }
        self.postMessage(error ? { type: 'error', job, error } : { type: 'complete', job });
    }

    self.addEventListener('message', event => {
        const message = event.data;
        if (!plainObject(message)) return;
        if (message.type === 'run') {
            if (started) return;
            started = true;
            void run(message);
        } else if (message.type === 'rpc-result' && !finished && message.job === job
            && Number.isSafeInteger(message.request)) {
            const item = pending.get(message.request);
            if (!item) return;
            pending.delete(message.request);
            clearTimeout(item.timer);
            try {
                item.resolve(responseLiteral(message.result));
            } catch (error) {
                item.resolve(failure(errorText(error)));
            }
        }
    });
})();
