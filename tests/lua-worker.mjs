import assert from 'node:assert/strict';
import { readFile, writeFile, mkdtemp, rm } from 'node:fs/promises';
import { existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { Worker } from 'node:worker_threads';

// Preserve the original 51 worker checks, using only packaged project assets.
const project = fileURLToPath(new URL('../lua-vm/', import.meta.url));
const runtimePath = join(project, 'luau-web.js');
const temporaryRoot = existsSync('/tmp/opencode') ? '/tmp/opencode' : tmpdir();
const testDirectory = await mkdtemp(join(temporaryRoot, 'syntax-luau-worker-'));
const cleanupOnExit = () => rmSync(testDirectory, { recursive: true, force: true });
process.once('exit', cleanupOnExit);

try {
const [runtime, workerCode, bootstrap] = await Promise.all([
    readFile(runtimePath, 'utf8'), readFile(project + '/worker.js', 'utf8'), readFile(project + '/bootstrap.luau', 'utf8'),
]);
assert.equal(runtime.match(/getHeapMax=\(\)=>2147483648/g)?.length, 2);
assert.equal(runtime.match(/assert\(!ENVIRONMENT_IS_WORKER,"worker environment detected but not enabled at build time \(add `worker` to `-sENVIRONMENT` to enable\)"\);/g)?.length, 1);
const patchedRuntime = runtime.replaceAll('getHeapMax=()=>2147483648', 'getHeapMax=()=>67108864')
    .replace('assert(!ENVIRONMENT_IS_WORKER,"worker environment detected but not enabled at build time (add `worker` to `-sENVIRONMENT` to enable)");', '');
const workerFile = testDirectory + '/assembled-worker.mjs';
await writeFile(workerFile, `import { parentPort } from 'node:worker_threads';
globalThis.self = {
    postMessage: message => parentPort.postMessage(message),
    addEventListener: (kind, callback) => parentPort.on(kind, data => callback({data})),
};
${patchedRuntime}
${workerCode}
`);
const browserWorkerFile = testDirectory + '/browser-mode-worker.mjs';
await writeFile(browserWorkerFile, `import { parentPort } from 'node:worker_threads';
globalThis.process = undefined;
globalThis.WorkerGlobalScope = class WorkerGlobalScope {};
globalThis.self = {
    postMessage: message => parentPort.postMessage(message),
    addEventListener: (kind, callback) => parentPort.on(kind, data => callback({data})),
};
globalThis.fetch = () => { throw new Error('Unexpected network request'); };
${patchedRuntime}
${workerCode}
`);

const tag = (ref, name, type) => ({ kind: 'instance', ref, name, class: type });
const graph = new Map([
    [1, { name: 'Game', class: 'DataModel', children: [2, 3], parent: null }],
    [2, { name: 'Workspace', class: 'Workspace', children: [4, 5], parent: 1, Gravity: 196.2 }],
    [3, { name: 'Players', class: 'Players', children: [], parent: 1 }],
    [4, { name: 'Block', class: 'Part', children: [6], parent: 2, Position: { kind: 'vector3', value: [1, 2, 3] },
        Color: { kind: 'color3', value: [0.1, 0.2, 0.3] }, Screen: { kind: 'vector2', value: [10, 20] },
        CFrame: { kind: 'cframe', value: [1, 2, 3, 1, 0, 0, 0, 1, 0, 0, 0, 1] } }],
    [5, { name: 'Folder', class: 'Folder', children: [], parent: 2 }],
    [6, { name: 'Nested', class: 'Folder', children: [], parent: 4 }],
]);
function instance(ref) {
    const row = graph.get(ref);
    return row ? tag(ref, row.name, row.class) : null;
}
function mock(call) {
    const { op, ref, key, args } = call;
    if (op === 'root') return { ok: true, value: instance(key === 'game' ? 1 : 2) };
    const row = graph.get(ref);
    if (!row) return { ok: false, error: 'Unknown instance' };
    if (op === 'get') {
        if (key === 'Name') return { ok: true, value: row.name };
        if (key === 'ClassName') return { ok: true, value: row.class };
        if (Object.hasOwn(row, key)) return { ok: true, value: row[key] };
        return { ok: false, error: 'Unsupported property: ' + key };
    }
    if (op === 'children') return { ok: true, value: row.children.map(instance) };
    if (op === 'parent') return { ok: true, value: instance(row.parent) };
    if (op === 'find') {
        let queue = [...row.children];
        for (let index = 0; index < queue.length; index++) {
            const child = graph.get(queue[index]);
            if (child.name === key) return { ok: true, value: instance(queue[index]) };
            if (args[0]) queue.push(...child.children);
        }
        return { ok: true, value: null };
    }
    if (op === 'service') {
        return ref === 1 && ['Workspace', 'Players'].includes(key)
            ? { ok: true, value: instance(key === 'Workspace' ? 2 : 3) }
            : { ok: false, error: 'Service is unavailable' };
    }
    if (op === 'set') return { ok: true, value: null };
    throw new Error('Unexpected RPC ' + JSON.stringify(call));
}

let passed = 0;
async function run(name, source, { rpc = mock, message = {}, bootstrapText = bootstrap, timeout = 12000, onStart, file = workerFile } = {}) {
    const worker = new Worker(pathToFileURL(file));
    const job = '0123456789abcdef0123456789abcdef';
    const messages = [];
    const calls = [];
    const started = performance.now();
    try {
        const result = await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error(name + ' worker did not finish')), timeout);
            worker.on('error', error => { clearTimeout(timer); reject(error); });
            worker.on('message', async data => {
                messages.push(data);
                if (data.type === 'rpc') {
                    calls.push(data.call);
                    try {
                        const result = await rpc(data.call, data, worker);
                        if (result !== undefined) worker.postMessage({ type: 'rpc-result', job, request: data.request, result });
                    } catch (error) {
                        clearTimeout(timer);
                        reject(error);
                    }
                } else if (data.type === 'complete' || data.type === 'error') {
                    clearTimeout(timer);
                    resolve(data);
                }
            });
            worker.postMessage({ type: 'run', job, source, bootstrap: bootstrapText, ...message });
            onStart?.(worker, job);
        });
        return { result, messages, calls, elapsed: performance.now() - started };
    } finally {
        await worker.terminate();
    }
}
function complete(name, test) {
    assert.equal(test.result.type, 'complete', name + ': ' + JSON.stringify(test.result));
    assert.equal(test.messages.filter(item => ['complete', 'error'].includes(item.type)).length, 1);
    passed++;
    console.log('PASS', name, Math.round(test.elapsed) + 'ms');
}
function failed(name, test, pattern) {
    assert.equal(test.result.type, 'error', name + ': ' + JSON.stringify(test.result));
    assert.match(test.result.error, pattern);
    assert.equal(test.messages.filter(item => ['complete', 'error'].includes(item.type)).length, 1);
    passed++;
    console.log('PASS', name, Math.round(test.elapsed) + 'ms');
}
const output = test => test.messages.filter(item => item.type === 'output');

const basics = await run('language', `
local function sum(...: number): number
    local result = 0
    for _, value in ipairs({...}) do result += value end
    return result
end
assert(sum(1,2,3) == 6)
local t = table.create(3, 7)
assert(#t == 3 and t[2] == 7)
local answer: string = if true then 'yes' else 'no'
print('hello', answer, 42, true, nil)
warn('warning')
assert(game ~= nil and workspace ~= nil)
`);
complete('language', basics);
assert.equal(basics.calls.length, 0);
assert.equal(output(basics)[0].text, 'hello\tyes\t42\ttrue\tnil');
assert.equal(output(basics)[1].kind, 'warn');

complete('typed values', await run('typed values', `
local a = Vector3.new(1,2,3)
assert(typeof(a) == 'Vector3' and a.X == 1 and a.Y == 2 and a.Z == 3)
assert(a + Vector3.one == Vector3.new(2,3,4))
assert(a - Vector3.one == Vector3.new(0,1,2))
assert(2 * a == a * 2 and a / 2 == Vector3.new(0.5,1,1.5))
assert(a * Vector3.new(2,3,4) == Vector3.new(2,6,12))
assert(-a == Vector3.new(-1,-2,-3))
assert(a:Dot(Vector3.one) == 6)
assert(Vector3.xAxis:Cross(Vector3.yAxis) == Vector3.zAxis)
assert(a:Lerp(Vector3.new(3,4,5), 0.5) == Vector3.new(2,3,4))
assert(Vector3.new(3,4,0).Magnitude == 5)
assert(math.abs(Vector3.new(3,4,0).Unit.X - 0.6) < 1e-12)
assert(a:Min(Vector3.new(-1,3,0)) == Vector3.new(-1,2,0))
assert(a:Max(Vector3.new(-1,3,0)) == Vector3.new(1,3,3))
assert(Vector2.new(3,4).Magnitude == 5)
assert(Vector2.xAxis:Cross(Vector2.yAxis) == 1)
local color = Color3.fromRGB(255,128,0)
assert(typeof(color) == 'Color3' and color.R == 1 and color.G == 128/255 and color.B == 0)
local h,s,v = Color3.new(0,1,0):ToHSV()
assert(math.abs(h - 1/3) < 1e-12 and s == 1 and v == 1)
assert(Color3.new():Lerp(Color3.new(1,1,1), .5) == Color3.new(.5,.5,.5))
assert(not pcall(function() a.X=2 end))
assert(not pcall(function() return Vector3.zero.Unit end))
assert(not pcall(function() return CFrame.new() end))
assert(not pcall(function() return task.spawn(function() end) end))
assert(Color3.fromHSV(0,1,1) == Color3.new(1,0,0))
assert(not pcall(function() return a:Min(nil) end))
print('typed ok')
`));

complete('Vector3 component methods', await run('Vector3 component methods', `
local a = Vector3.new(-1.25, 0, 2.75)
assert(a:Abs() == Vector3.new(1.25, 0, 2.75))
assert(a:Ceil() == Vector3.new(-1, 0, 3))
assert(a:Floor() == Vector3.new(-2, 0, 2))
assert(a:Sign() == Vector3.new(-1, 0, 1))
assert(Vector3.new(-0.0, -1e-300, 1e-300):Sign() == Vector3.new(0, -1, 1))
assert(Vector3.new(-2, 0, 3):Ceil() == Vector3.new(-2, 0, 3))
assert(Vector3.new(-2, 0, 3):Floor() == Vector3.new(-2, 0, 3))
assert(Vector3.new(-1e308, 1e308, 0):Abs() == Vector3.new(1e308, 1e308, 0))
assert(Vector3.new(-1e308, 1e308, 0):Ceil() == Vector3.new(-1e308, 1e308, 0))
assert(Vector3.new(-1e308, 1e308, 0):Floor() == Vector3.new(-1e308, 1e308, 0))
assert(a == Vector3.new(-1.25, 0, 2.75))
`));

complete('Vector3 Angle boundaries', await run('Vector3 Angle boundaries', `
local function near(actual, expected)
    assert(math.abs(actual - expected) < 1e-12)
end
near(Vector3.xAxis:Angle(Vector3.yAxis), math.pi / 2)
near(Vector3.yAxis:Angle(Vector3.xAxis), math.pi / 2)
near(Vector3.xAxis:Angle(-Vector3.xAxis), math.pi)
near(Vector3.xAxis:Angle(Vector3.xAxis), 0)
near(Vector3.new(3, 4, 0):Angle(Vector3.new(0, 10, 0)), math.acos(0.8))
assert(Vector3.zero:Angle(Vector3.zero) == 0)
assert(Vector3.zero:Angle(Vector3.one) == 0 and Vector3.one:Angle(Vector3.zero) == 0)
assert(Vector3.new(1e-13, 0, 0):Angle(Vector3.yAxis) == 0)
assert(Vector3.yAxis:Angle(Vector3.new(0, 0, 1e-300)) == 0)
near(Vector3.new(1e-12, 0, 0):Angle(Vector3.yAxis), math.pi / 2)
near(Vector3.new(8e-13, 8e-13, 0):Angle(Vector3.zAxis), math.pi / 2)
near(Vector3.new(1e308, 1e308, 0):Angle(Vector3.zAxis), math.pi / 2)
near(Vector3.new(1e308, 1e308, 0):Angle(Vector3.new(-1e308, -1e308, 0)), math.pi)
for _, vector in ipairs({Vector3.new(1, 1, 1), Vector3.new(1, 2, 3), Vector3.new(1e308, 1, 0)}) do
    local angle = vector:Angle(vector)
    assert(angle == angle and angle >= 0 and angle < 1e-7)
end
`));

complete('Vector3 FuzzyEq tolerances', await run('Vector3 FuzzyEq tolerances', `
assert(Vector3.zero:FuzzyEq(Vector3.new(1e-5, -1e-5, 1e-5)))
assert(Vector3.zero:FuzzyEq(Vector3.new(1e-5, -1e-5, 1e-5), nil))
assert(not Vector3.zero:FuzzyEq(Vector3.new(1.00001e-5, 0, 0)))
assert(not Vector3.zero:FuzzyEq(Vector3.new(0, -1.00001e-5, 0)))
assert(not Vector3.zero:FuzzyEq(Vector3.new(0, 0, 1.00001e-5)))
assert(Vector3.zero:FuzzyEq(Vector3.new(0.125, -0.125, 0.125), 0.125))
assert(not Vector3.zero:FuzzyEq(Vector3.new(0, 0, 0.1250001), 0.125))
assert(Vector3.one:FuzzyEq(Vector3.one, 0))
assert(Vector3.zero:FuzzyEq(Vector3.zero, -0.0))
assert(not Vector3.zero:FuzzyEq(Vector3.new(1e-300, 0, 0), 0))
assert(not Vector3.new(1e10, 0, 0):FuzzyEq(Vector3.new(1e10 + 1, 0, 0)))
assert(Vector3.new(1e308, 0, 0):FuzzyEq(Vector3.new(1e308, 0, 0), 0))
assert(not Vector3.new(1e308, 0, 0):FuzzyEq(Vector3.new(-1e308, 0, 0), 1e308))
for _, epsilon in ipairs({-1, -1e-300, math.huge, -math.huge, 0/0, '0.1', false, {}}) do
    local ok, message = pcall(function() return Vector3.zero:FuzzyEq(Vector3.zero, epsilon) end)
    assert(not ok and string.find(message, 'Epsilon', 1, true))
end
`));

complete('Vector3 method validation and immutability', await run('Vector3 method validation and immutability', `
local vector = Vector3.new(-1.25, 0, 2.75)
for _, name in ipairs({'Abs', 'Ceil', 'Floor', 'Sign'}) do
    local method = vector[name]
    local result = method(vector)
    assert(type(result) == 'userdata' and typeof(result) == 'Vector3')
    assert(getmetatable(result) == 'Vector3')
    assert(not pcall(function() result.X = 99 end))
    assert(not pcall(function() result[name] = function() end end))
    assert(not pcall(function() rawset(result, 'X', 99) end))
    assert(not pcall(function() setmetatable(result, {}) end))
    assert(not pcall(function() method() end))
    for _, invalid in ipairs({Vector2.one, Color3.new(), {}, 1, false}) do
        assert(not pcall(function() method(invalid) end))
    end
end
for _, name in ipairs({'Angle', 'FuzzyEq'}) do
    local method = vector[name]
    assert(not pcall(function() method(nil, vector) end))
    assert(not pcall(function() method(vector) end))
    assert(not pcall(function() method(Vector2.one, vector) end))
    for _, invalid in ipairs({Vector2.one, Color3.new(), {}, 1, false}) do
        assert(not pcall(function() method(vector, invalid) end))
    end
end
for _, invalid in ipairs({math.huge, -math.huge, 0/0, '1', false, {}}) do
    for axis = 1, 3 do
        local values = {0, 0, 0}
        values[axis] = invalid
        assert(not pcall(function() Vector3.new(table.unpack(values)) end))
    end
end
assert(vector == Vector3.new(-1.25, 0, 2.75))
`));

complete('Color3 HSV roundtrip and hue wrapping', await run('Color3 HSV roundtrip and hue wrapping', `
local function sameColor(actual, expected)
    assert(math.abs(actual.R - expected.R) < 1e-12)
    assert(math.abs(actual.G - expected.G) < 1e-12)
    assert(math.abs(actual.B - expected.B) < 1e-12)
end
for index, color in ipairs({
    Color3.new(1,0,0), Color3.new(1,1,0), Color3.new(0,1,0),
    Color3.new(0,1,1), Color3.new(0,0,1), Color3.new(1,0,1),
}) do
    sameColor(Color3.fromHSV((index - 1) / 6, 1, 1), color)
end
for _, color in ipairs({
    Color3.new(), Color3.new(1,1,1), Color3.new(.25,.25,.25),
    Color3.fromRGB(12,128,250), Color3.new(.9,.1,.3), Color3.new(.2,.8,.4),
}) do
    local h, s, v = color:ToHSV()
    sameColor(Color3.fromHSV(h,s,v), color)
end
for index = 0, 24 do
    local hue = index / 24
    local color = Color3.fromHSV(hue, .65, .8)
    local h, s, v = color:ToHSV()
    assert(math.abs(h - hue % 1) < 1e-12 and math.abs(s - .65) < 1e-12 and math.abs(v - .8) < 1e-12)
    sameColor(Color3.fromHSV(h,s,v), color)
    sameColor(Color3.fromHSV(hue - 3, .65, .8), color)
    sameColor(Color3.fromHSV(hue + 7, .65, .8), color)
end
sameColor(Color3.fromHSV(-.25,1,1), Color3.fromHSV(.75,1,1))
assert(Color3.fromHSV(1,1,1) == Color3.new(1,0,0))
assert(Color3.fromHSV(-1,1,1) == Color3.new(1,0,0))
assert(Color3.fromHSV(1e308,1,1) == Color3.new(1,0,0))
assert(Color3.fromHSV(-1e308,1,1) == Color3.new(1,0,0))
`));

complete('Color3 HSV edges, validation and immutability', await run('Color3 HSV edges, validation and immutability', `
assert(Color3.fromHSV(.8,0,.25) == Color3.new(.25,.25,.25))
assert(Color3.fromHSV(.8,-2,.25) == Color3.new(.25,.25,.25))
assert(Color3.fromHSV(.8,-1e308,1e308) == Color3.new(1e308,1e308,1e308))
assert(Color3.fromHSV(.8,1,0) == Color3.new())
assert(Color3.fromHSV(0,1,2) == Color3.new(2,0,0))
assert(Color3.fromHSV(0,2,1) == Color3.new(1,-1,-1))
assert(Color3.fromHSV(0,1,-2) == Color3.new(-2,0,0))
assert(Color3.fromHSV(0,0,-2) == Color3.new(-2,-2,-2))
assert(not pcall(function() Color3.fromHSV() end))
for axis, label in ipairs({'Hue', 'Saturation', 'Value'}) do
    for _, invalid in ipairs({math.huge, -math.huge, 0/0, '1', false, {}}) do
        local values = {0, 0, 1}
        values[axis] = invalid
        local ok, message = pcall(function() Color3.fromHSV(table.unpack(values)) end)
        assert(not ok and string.find(message, label, 1, true))
    end
    local values = {0, 0, 1}
    values[axis] = nil
    assert(not pcall(function() Color3.fromHSV(values[1], values[2], values[3]) end))
end
local ok, message = pcall(function() Color3.fromHSV(0,1e308,1e308) end)
assert(not ok and string.find(message, 'finite', 1, true))
local color = Color3.fromHSV(0,1,1)
assert(type(color) == 'userdata' and typeof(color) == 'Color3' and getmetatable(color) == 'Color3')
assert(not pcall(function() color.R = 0 end))
assert(not pcall(function() color.ToHSV = function() end end))
assert(not pcall(function() rawset(color, 'R', 0) end))
assert(not pcall(function() setmetatable(color, {}) end))
assert(not pcall(function() Color3.fromHSV = function() end end))
assert(color == Color3.new(1,0,0))
`));

const proxies = await run('proxies', `
assert(typeof(game) == 'Instance' and typeof(workspace) == 'Instance')
assert(game.Name == 'Game' and game.ClassName == 'DataModel')
assert(game:GetService('Workspace') == workspace)
assert(workspace.Parent == game and game.Parent == nil)
local part = workspace:FindFirstChild('Block')
assert(part.Name == 'Block' and part.ClassName == 'Part' and part.Parent == workspace)
assert(part:IsA('BasePart') and part:IsA('PVInstance') and part:IsA('Instance'))
assert(not part:IsA('Model'))
assert(workspace:FindFirstChildOfClass('Part') == part)
assert(#workspace:GetChildren() == 2 and #workspace:GetDescendants() == 3)
assert(workspace:FindFirstChild('Nested', true).Name == 'Nested')
assert(workspace:FindFirstChild('Nested') == nil)
assert(workspace:WaitForChild('Missing', 0) == nil)
assert(workspace:WaitForChild('Block', 0) == part)
assert(typeof(part.Position) == 'Vector3' and part.Position == Vector3.new(1,2,3))
assert(typeof(part.Color) == 'Color3' and part.Color.G == .2)
assert(typeof(part.Screen) == 'Vector2' and part.Screen.Y == 20)
local cf = part.CFrame
assert(typeof(cf) == 'CFrame' and cf.Position == Vector3.new(1,2,3))
assert(cf.RightVector == Vector3.xAxis and cf.UpVector == Vector3.yAxis and cf.LookVector == -Vector3.zAxis)
local x,y,z,r00,r01,r02,r10,r11,r12,r20,r21,r22 = cf:GetComponents()
assert(x==1 and y==2 and z==3 and r00==1 and r11==1 and r22==1 and r01==0 and r02==0)
workspace.Gravity = 100
part.Position = Vector3.new(4,5,6)
part.Color = Color3.fromRGB(255,0,0)
assert(not pcall(function() part.CFrame = cf end))
assert(not pcall(function() part.Parent = workspace end))
assert(not pcall(function() rawset(part, 'Name', 'fake') end))
print(part, 'bridge ok')
`);
complete('proxies', proxies);
assert.deepEqual(proxies.calls.filter(call => call.op === 'set').map(call => call.args), [[100], [4,5,6], [1,0,0]]);
assert.deepEqual(proxies.calls.find(call => call.op === 'root'), { op: 'root', ref: 0, key: 'game', args: [] });

{
    const tree = new Map([...graph].map(([ref, row]) => [ref, { ...row, children: [...row.children] }]));
    tree.get(2).children.push(7);
    tree.get(2).CurrentCamera = tag(7, 'Camera', 'Camera');
    tree.get(2).Orphan = tag(13, 'Orphan', 'Folder');
    tree.get(3).children = [9, 10, 11];
    tree.get(5).children = [8];
    tree.get(6).children = [12];
    tree.set(7, { name: 'Camera', class: 'Camera', children: [], parent: 2 });
    tree.set(8, { name: 'Humanoid', class: 'Humanoid', children: [], parent: 5 });
    tree.set(9, { name: 'Alice', class: 'Player', children: [], parent: 3 });
    tree.set(10, { name: 'NotAPlayer', class: 'Folder', children: [], parent: 3 });
    tree.set(11, { name: 'Bob', class: 'Player', children: [], parent: 3 });
    tree.set(12, { name: 'Mesh', class: 'MeshPart', children: [], parent: 6 });
    tree.set(13, { name: 'Orphan', class: 'Folder', children: [], parent: null });
    const treeTag = ref => {
        const row = tree.get(ref);
        return row ? tag(ref, row.name, row.class) : null;
    };
    const treeRpc = call => {
        const { op, ref, key, args } = call;
        const row = tree.get(ref);
        if (op === 'get' && row) {
            if (key === 'Name') return { ok: true, value: row.name };
            if (key === 'ClassName') return { ok: true, value: row.class };
            if (Object.hasOwn(row, key)) return { ok: true, value: row[key] };
        }
        if (op === 'children' && row) return { ok: true, value: row.children.map(treeTag) };
        if (op === 'parent' && row) return { ok: true, value: treeTag(row.parent) };
        if (op === 'set') {
            if (ref !== 7 || key !== 'CameraSubject' || args.length !== 1 || tree.get(args[0])?.class !== 'Humanoid') {
                return { ok: false, error: 'Unsupported CameraSubject reference' };
            }
            row.CameraSubject = treeTag(args[0]);
            return { ok: true, value: true };
        }
        return mock(call);
    };

    const helpers = await run('instance compatibility helpers', `
local players = game:GetService('Players'):GetPlayers()
assert(#players == 2 and players[1].Name == 'Alice' and players[2].Name == 'Bob')
assert(players[1].ClassName == 'Player' and players[1].Parent == game:GetService('Players'))
local part = workspace:FindFirstChild('Block')
local nested = part:FindFirstChild('Nested')
assert(game:GetFullName() == 'Game')
assert(workspace:GetFullName() == 'Workspace')
assert(part:GetFullName() == 'Workspace.Block')
assert(nested:GetFullName() == 'Workspace.Block.Nested')
assert(workspace.Orphan:GetFullName() == 'Orphan')
assert(nested:IsDescendantOf(part) and nested:IsDescendantOf(workspace) and nested:IsDescendantOf(game))
assert(not part:IsDescendantOf(part) and not workspace:IsDescendantOf(nested))
assert(not game:IsDescendantOf(workspace) and not workspace.Orphan:IsDescendantOf(game))
assert(workspace:FindFirstChildWhichIsA('BasePart') == part)
assert(workspace:FindFirstChildWhichIsA('Humanoid') == nil)
assert(workspace:FindFirstChildWhichIsA('Humanoid', true).Name == 'Humanoid')
assert(workspace:FindFirstChildWhichIsA('TriangleMeshPart', true).Name == 'Mesh')
assert(workspace:FindFirstChildWhichIsA('Player', true) == nil)
assert(not pcall(function() workspace:GetPlayers() end))
assert(not pcall(function() part:IsDescendantOf(nil) end))
assert(not pcall(function() part:IsDescendantOf({kind='instance', ref=2}) end))
assert(not pcall(function() workspace:FindFirstChildWhichIsA('', true) end))
assert(not pcall(function() workspace:FindFirstChildWhichIsA('Part', 1) end))
assert(not pcall(workspace.GetFullName, {}))
`, { rpc: treeRpc });
    complete('instance compatibility helpers', helpers);
    assert.equal(helpers.calls.filter(call => call.op === 'set').length, 0);
    assert(helpers.calls.every(call => ['root', 'get', 'children', 'parent', 'find', 'service'].includes(call.op)));

    const subjects = await run('opaque CameraSubject assignment', `
local camera = workspace.CurrentCamera
local humanoid = workspace:FindFirstChildWhichIsA('Humanoid', true)
local part = workspace:FindFirstChild('Block')
camera.CameraSubject = humanoid
assert(camera.CameraSubject == humanoid)
assert(not pcall(function() part.Position = humanoid end))
assert(not pcall(function() part.CameraSubject = humanoid end))
assert(not pcall(function() workspace.CurrentCamera = camera end))
assert(not pcall(function() camera.Other = humanoid end))
assert(not pcall(function() camera.CameraSubject = 8 end))
assert(not pcall(function() camera.CameraSubject = nil end))
assert(not pcall(function() camera.CameraSubject = {kind='instance',ref=8} end))
assert(not pcall(function() camera.CameraSubject = Vector3.zero end))
assert(not pcall(function() camera.CameraSubject = part end))
assert(camera.CameraSubject == humanoid)
`, { rpc: treeRpc });
    complete('opaque CameraSubject assignment', subjects);
    assert.deepEqual(subjects.calls.filter(call => call.op === 'set'), [
        { op: 'set', ref: 7, key: 'CameraSubject', args: [8] },
        { op: 'set', ref: 7, key: 'CameraSubject', args: [4] },
    ]);

    const early = await run('class search returns before unrelated traversal', `
assert(workspace:FindFirstChildWhichIsA('BasePart', true).Name == 'Block')
`, { rpc: call => {
        if (call.op === 'children' && call.ref !== 2) throw new Error('Unrelated subtree was traversed');
        return treeRpc(call);
    } });
    complete('class search returns before unrelated traversal', early);
    assert.equal(early.calls.filter(call => call.op === 'children').length, 1);

    for (const [name, source, blocked] of [
        ['GetPlayers session errors', "game:GetService('Players'):GetPlayers()", 'children'],
        ['GetFullName session errors', 'workspace:GetFullName()', 'parent'],
        ['IsDescendantOf session errors', 'workspace:IsDescendantOf(game)', 'parent'],
        ['class search session errors', "workspace:FindFirstChildWhichIsA('Part', true)", 'children'],
        ['CameraSubject session errors', "workspace.CurrentCamera.CameraSubject = workspace:FindFirstChildWhichIsA('Humanoid', true)", 'set'],
    ]) {
        failed(name, await run(name, source, { rpc: call => call.op === blocked
            ? { ok: false, error: 'Roblox session changed' } : treeRpc(call) }), /Roblox session changed/);
    }

    for (const [name, source] of [
        ['GetPlayers fresh session check', "local players = game:GetService('Players'); players:GetPlayers(); players:GetPlayers()"],
        ['class search fresh session check', "workspace:FindFirstChildWhichIsA('BasePart'); workspace:FindFirstChildWhichIsA('BasePart')"],
    ]) {
        let childQueries = 0;
        const result = await run(name, source, { rpc: call => call.op === 'children' && ++childQueries === 2
            ? { ok: false, error: 'Roblox session changed' } : treeRpc(call) });
        failed(name, result, /Roblox session changed/);
        assert.equal(childQueries, 2);
    }

    failed('IsA retains live session errors', await run('IsA retains live session errors', `
local child = workspace:FindFirstChild('Block')
child:IsA('BasePart')
`, { rpc: call => call.op === 'get' && call.key === 'ClassName'
        ? { ok: false, error: 'Roblox session changed' } : treeRpc(call) }), /Roblox session changed/);
}

{
    const children = [
        tag(10, 'Hat', 'Accessory'),
        tag(11, 'Unknown', 'UnlistedClass'),
        tag(12, 'Humanoid', 'Humanoid'),
        tag(13, 'Mesh', 'MeshPart'),
        tag(14, 'Alice', 'Player'),
    ];
    const classRpc = call => {
        if (call.op === 'children' && [2, 3].includes(call.ref)) return { ok: true, value: children };
        if (call.op === 'get' && call.key === 'ClassName' && call.ref >= 10) {
            return { ok: true, value: children.find(child => child.ref === call.ref)?.class };
        }
        return mock(call);
    };

    complete('class search skips nonmatching unknown classes for exact queries', await run(
        'class search skips nonmatching unknown classes for exact queries', `
local children = workspace:GetChildren()
assert(workspace:FindFirstChildWhichIsA('Humanoid') == children[3])
assert(workspace:FindFirstChildWhichIsA('Player') == children[5])
assert(workspace:FindFirstChildWhichIsA('Accessory') == children[1])
assert(workspace:FindFirstChildWhichIsA('Accoutrement') == children[1])
assert(workspace:FindFirstChildWhichIsA('UnlistedClass') == children[2])
assert(children[1]:IsA('Accoutrement') and not children[1]:IsA('BasePart'))
local players = game:GetService('Players'):GetPlayers()
assert(#players == 1 and players[1] == children[5])
`, { rpc: classRpc }));

    complete('Accessory does not block inherited class matches', await run(
        'Accessory does not block inherited class matches', `
local children = workspace:GetChildren()
assert(workspace:FindFirstChildWhichIsA('BasePart') == children[3])
`, { rpc: call => call.op === 'children' && call.ref === 2
        ? { ok: true, value: children.filter(child => child.class !== 'UnlistedClass') } : classRpc(call) }));

    failed('unknown inheritance remains explicit before a known match', await run(
        'unknown inheritance remains explicit before a known match', "workspace:FindFirstChildWhichIsA('BasePart')",
        { rpc: classRpc }), /inheritance is unavailable for class UnlistedClass when checking BasePart/);

    const missingMetadata = call => {
        const response = classRpc(call);
        if (call.op === 'children' && Array.isArray(response.value)) {
            return { ok: true, value: response.value.map(({ ref }) => ({ kind: 'instance', ref })) };
        }
        return response;
    };
    for (const [name, source, expectedRefs] of [
        ['class search missing metadata fallback', "assert(workspace:FindFirstChildWhichIsA('Humanoid') ~= nil)", [10, 11, 12]],
        ['GetPlayers missing metadata fallback', "assert(#game:GetService('Players'):GetPlayers() == 1)", [3, 10, 11, 12, 13, 14]],
    ]) {
        const result = await run(name, source, { rpc: missingMetadata });
        complete(name, result);
        assert.deepEqual(result.calls.filter(call => call.op === 'get' && call.key === 'ClassName')
            .map(call => call.ref), expectedRefs);
    }
    for (const [name, source] of [
        ['class search missing metadata errors', "workspace:FindFirstChildWhichIsA('Humanoid')"],
        ['GetPlayers missing metadata errors', "game:GetService('Players'):GetPlayers()"],
    ]) {
        failed(name, await run(name, source, { rpc: call => call.op === 'get'
            && call.key === 'ClassName' && call.ref === 11
            ? { ok: false, error: 'Lua reference expired' } : missingMetadata(call) }), /Lua reference expired/);
    }
}

{
    const children = Array.from({ length: 512 }, (_, index) => tag(10 + index, 'Child' + index,
        index === 511 ? 'Humanoid' : index % 2 ? 'UnlistedClass' : 'Accessory'));
    const search = await run('sizeable direct class searches bound RPC count', `
local humanoid = workspace:FindFirstChildWhichIsA('Humanoid')
assert(typeof(humanoid) == 'Instance')
assert(workspace:FindFirstChildOfClass('Humanoid') == humanoid)
`, { rpc: call => call.op === 'children' && call.ref === 2
        ? { ok: true, value: children } : mock(call) });
    complete('sizeable direct class searches bound RPC count', search);
    assert.equal(search.calls.length, 3);
    assert.equal(search.calls.filter(call => call.op === 'children').length, 2);
    assert.equal(search.calls.filter(call => call.op === 'get' && call.key === 'ClassName').length, 0);

    const playerChildren = children.map((child, index) => ({ ...child,
        class: index % 3 === 2 ? 'Player' : index % 2 ? 'UnlistedClass' : 'Accessory' }));
    const players = await run('sizeable GetPlayers bounds RPC count', `
local players = game:GetService('Players'):GetPlayers()
assert(#players == 170 and typeof(players[1]) == 'Instance')
assert(players[1] ~= players[170])
`, { rpc: call => call.op === 'children' && call.ref === 3
        ? { ok: true, value: playerChildren } : mock(call) });
    complete('sizeable GetPlayers bounds RPC count', players);
    assert.equal(players.calls.length, 4);
    assert.deepEqual(players.calls.filter(call => call.op === 'get' && call.key === 'ClassName')
        .map(call => call.ref), [3]);
}

for (const [method, source] of [
    ['GetFullName', 'workspace:GetFullName()'],
    ['IsDescendantOf', 'workspace:IsDescendantOf(game)'],
]) {
    const bounded = await run(method + ' ancestry bounds', source, { rpc: call => {
        if (call.op === 'root') return mock(call);
        if (call.op === 'parent') return { ok: true, value: tag(call.ref + 1, 'Ancestor', 'Folder') };
        if (call.op === 'get') return { ok: true, value: call.key === 'ClassName' ? 'Folder' : 'Ancestor' };
        throw new Error('Unexpected ancestry operation');
    } });
    failed(method + ' ancestry bounds', bounded, /256 parent queries/);
    assert.equal(bounded.calls.filter(call => call.op === 'parent').length, 256);

    const cyclic = await run(method + ' ancestry cycles', source, { rpc: call => {
        if (call.op === 'parent') return { ok: true, value: instance(call.ref === 2 ? 4 : 2) };
        return mock(call);
    } });
    failed(method + ' ancestry cycles', cyclic, /parent cycle/);
    assert.equal(cyclic.calls.filter(call => call.op === 'parent').length, 2);
}

const classQueryCap = await run('class search query bound', "workspace:FindFirstChildWhichIsA('Camera', true)", {
    rpc: call => {
        if (call.op === 'root') return mock(call);
        if (call.op === 'children') return { ok: true, value: [tag(call.ref + 1, 'Child', 'Folder')] };
        if (call.op === 'get' && call.key === 'ClassName') return { ok: true, value: 'Folder' };
        throw new Error('Unexpected class traversal operation');
    },
});
failed('class search query bound', classQueryCap, /256 child queries/);
assert.equal(classQueryCap.calls.filter(call => call.op === 'children').length, 256);

const classNodeCap = await run('class search instance bound', "workspace:FindFirstChildWhichIsA('Camera', true)", {
    rpc: call => {
        if (call.op === 'root') return mock(call);
        if (call.op === 'children') return { ok: true, value: Array.from({ length: call.ref === 2 ? 1024 : 1025 },
            (_, index) => ({ kind: 'instance', ref: (call.ref === 2 ? 10 : 1034) + index })) };
        if (call.op === 'get' && call.key === 'ClassName') return { ok: true, value: 'Folder' };
        throw new Error('Unexpected class traversal operation');
    },
});
failed('class search instance bound', classNodeCap, /2048 instances/);
assert.equal(classNodeCap.calls.filter(call => call.op === 'children').length, 2);

const classCycle = await run('class search skips cycles', "assert(workspace:FindFirstChildWhichIsA('Humanoid', true) == nil)", {
    rpc: call => call.op === 'children'
        ? { ok: true, value: [instance(call.ref === 2 ? 4 : 2)] } : mock(call),
});
complete('class search skips cycles', classCycle);
assert.equal(classCycle.calls.filter(call => call.op === 'children').length, 2);

{
    const worker = new Worker(pathToFileURL(workerFile));
    const messages = [];
    let parentCalls = 0;
    try {
        await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('Ancestry traversal did not start')), 12000);
            worker.on('error', error => { clearTimeout(timer); reject(error); });
            worker.on('message', message => {
                messages.push(message);
                if (message.type === 'error' || message.type === 'complete') {
                    clearTimeout(timer);
                    reject(new Error('Traversal ended before cancellation: ' + JSON.stringify(message)));
                } else if (message.type === 'rpc') {
                    const call = message.call;
                    if (call.op === 'parent' && ++parentCalls === 3) {
                        clearTimeout(timer);
                        resolve();
                        return;
                    }
                    const result = call.op === 'parent'
                        ? { ok: true, value: tag(call.ref + 1, 'Ancestor', 'Folder') }
                        : call.op === 'get' ? { ok: true, value: call.key === 'ClassName' ? 'Folder' : 'Ancestor' } : mock(call);
                    worker.postMessage({ type: 'rpc-result', job: message.job, request: message.request, result });
                }
            });
            worker.postMessage({ type: 'run', job: '0123456789abcdef0123456789abcdef',
                source: 'workspace:GetFullName()', bootstrap });
        });
    } finally {
        await worker.terminate();
    }
    assert.equal(parentCalls, 3);
    assert.equal(messages.filter(message => ['complete', 'error'].includes(message.type)).length, 0);
    passed++;
    console.log('PASS ancestry traversal cancellation, no fabricated completion');
}

complete('host globals hidden', await run('host globals hidden', `
assert(_G == getfenv())
for _, env in ipairs({_G, getfenv(0), getfenv(print), getfenv(game.GetChildren)}) do
    assert(env.__syntax_rpc == nil and env.__syntax_wait == nil)
    assert(env.io == nil and env.require == nil and env.python == nil and env.js == nil)
    assert(env.os.execute == nil and env.os.remove == nil and env.os.rename == nil)
    assert(env.getrawmetatable == nil and env.setreadonly == nil and env.newuserdata == nil)
    assert(env.fetch == nil and env.WebSocket == nil and env.process == nil)
end
assert(not pcall(function() return print.constructor end))
assert(not pcall(function() return game.constructor end))
assert(not pcall(function() setmetatable(game, {}) end))
assert(not pcall(function() game:HttpGet('https://invalid.example') end))
print('hidden ok')
`));

failed('compile error', await run('compile error', 'local = invalid'), /Expected|identifier|syntax/i);
failed('runtime error', await run('runtime error', "error('intentional runtime error')"), /intentional runtime error/);
failed('source size', await run('source size', 'x'.repeat(65537)), /64 KiB/);
failed('source utf8 size', await run('source utf8 size', '--' + 'é'.repeat(40000)), /64 KiB/);
failed('bad job', await run('bad job', '', { message: { job: 'bad' } }), /identifier/);

const hostileString = '\0\x01\x1f\x7f"\\\n\r\t snowman ☃ 😀 ]=];error("injected") --';
const literalTest = await run('escaped strings', `
local value = workspace.Payload
assert(value.text == ${JSON.stringify(hostileString).replace(/\\u([0-9a-f]{4})/gi, (_, hex) => '\\' + parseInt(hex,16).toString().padStart(3, '0'))})
assert(value.items[1] == true and value.items[2] == false and value.items[3] == 1.25e-10)
assert(value.empty == nil and value.dict['constructor'] == 'safe' and value.dict['__proto__'] == 'safe too')
print('literal ok')
`, { rpc: call => call.key === 'Payload' ? { ok: true, value: { text: hostileString, items: [true,false,1.25e-10], empty: null,
    dict: JSON.parse('{"constructor":"safe","__proto__":"safe too"}') } } : mock(call) });
complete('escaped strings', literalTest);

for (const [name, result, pattern] of [
    ['invalid envelope', { ok: 'true', value: 1 }, /Invalid external RPC response/],
    ['nonfinite response', { ok: true, value: Infinity }, /non-finite/],
    ['invalid object response', { ok: true, value: new Date() }, /plain JSON/],
    ['oversize response', { ok: true, value: 'z'.repeat(70000) }, /too large/],
    ['deep response', { ok: true, value: Array.from({length:20}).reduce(a => ({nested:a}), 1) }, /too complex/],
    ['native error', { ok: false, error: 'Native refused request' }, /Native refused request/],
    ['incomplete cframe', { ok: true, value: { kind: 'cframe', value: [1,2,3] } }, /component count/],
    ['unknown type', { ok: true, value: {kind:'mystery', value:[]} }, /Unsupported external value type/],
]) {
    failed(name, await run(name, 'print(workspace.Property)', { rpc: call => call.op === 'root' ? mock(call) : result }), pattern);
}

const manyLines = await run('output line cap', "for i=1,300 do print(i) end");
complete('output line cap', manyLines);
assert.equal(output(manyLines).length, 256);
const manyBytes = await run('output byte cap', "for i=1,100 do print(string.rep('é', 3000)) end");
complete('output byte cap', manyBytes);
assert.equal(output(manyBytes).reduce((sum,row) => sum + Buffer.byteLength(row.text), 0), 65536);
assert(output(manyBytes).every(row => Buffer.byteLength(row.text) <= 4096 && !row.text.includes('�')));
const multiline = await run('multiline output', "print('a\\r\\nb\\nc\\rd'); print('')");
complete('multiline output', multiline);
assert.deepEqual(output(multiline).map(row => row.text), ['a','b','c','d','']);

const delayed = await run('bounded wait', "local dt = task.wait(.02); assert(type(dt)=='number' and dt>=.01); assert(not pcall(task.wait,2)); print('wait ok')");
complete('bounded wait', delayed);
const timedOut = await run('rpc timeout', 'print(workspace.Name)', { rpc: () => undefined });
failed('rpc timeout', timedOut, /timed out after 3 seconds/);
assert(timedOut.elapsed >= 3000);

const singleRun = await run('run once', "print('first')", {
    onStart: (worker, job) => worker.postMessage({ type: 'run', job, source: "error('second run')", bootstrap }),
});
complete('run once', singleRun);
assert.deepEqual(output(singleRun).map(row => row.text), ['first']);

const matched = await run('rpc matching', 'assert(workspace.Name == "Workspace")', {
    rpc: (call, message, worker) => {
        worker.postMessage({ type: 'rpc-result', job: 'ffffffffffffffffffffffffffffffff', request: message.request, result: { ok: true, value: 'wrong job' } });
        worker.postMessage({ type: 'rpc-result', job: message.job, request: message.request + 500, result: { ok: true, value: 'wrong request' } });
        return mock(call);
    },
});
complete('rpc matching', matched);

complete('browser worker mode, no network', await run('browser worker mode, no network', `
print('worker mode')
assert(workspace.Name == 'Workspace')
assert(typeof(Vector3.one) == 'Vector3')
assert(__syntax_rpc == nil and __syntax_wait == nil)
`, { file: browserWorkerFile }));

complete('coroutines', await run('coroutines', `
local values = {}
for i=1,3 do
    local thread = coroutine.create(function()
        values[i] = workspace.Name
        task.wait(.001)
    end)
    local ok, message = coroutine.resume(thread)
    assert(ok, message)
end
assert(#values == 3 and values[3] == 'Workspace')
print('coroutines ok')
`, { rpc: call => new Promise(resolve => setTimeout(() => resolve(mock(call)), 10)) }));

const waitDeadline = await run('WaitForChild includes RPC time', `
local start = os.clock()
assert(workspace:WaitForChild('Missing', .1) == nil)
assert(os.clock() - start < .24)
print('deadline ok')
`, { rpc: call => new Promise(resolve => setTimeout(() => resolve(mock(call)), call.op === 'find' ? 65 : 0)) });
complete('WaitForChild includes RPC time', waitDeadline);

complete('bootstrap builtins stable', await run('bootstrap builtins stable', `
local oldAssert = assert
local oldVector3 = Vector3
math = {}; string = {}; table = {}; pairs = false; ipairs = false; tonumber = false
newproxy = false; getmetatable = false; setmetatable = false
oldAssert(workspace.Name == 'Workspace')
oldAssert((oldVector3.one + oldVector3.one).X == 2)
print('stable builtins')
`));

for (const [name, result, pattern] of [
    ['cyclic response', (() => { const value = {}; value.self = value; return {ok:true,value}; })(), /plain JSON/],
    ['typed array response', {ok:true,value:new Uint8Array([1,2])}, /plain JSON/],
    ['bigint response', {ok:true,value:1n}, /plain JSON/],
    ['sparse response', {ok:true,value:[,1]}, /invalid array/],
    ['response literal size', {ok:true,value:'😀'.repeat(16000)}, /128 KiB/],
    ['response nodes', {ok:true,value:Array(5000).fill(1)}, /too complex/],
    ['invalid instance ref', {ok:true,value:{kind:'instance',ref:-1,name:'fake',class:'Part'}}, /instance tag/],
    ['invalid instance class', {ok:true,value:{kind:'instance',ref:12,name:'fake',class:2}}, /instance tag/],
    ['invalid vector arity', {ok:true,value:{kind:'vector3',value:[1,2]}}, /component count/],
]) {
    failed(name, await run(name, 'print(workspace.Property)', { rpc: call => call.op === 'root' ? mock(call) : result }), pattern);
}

const scalarWrites = await run('scalar writes', `
workspace.Enabled = true
workspace.Label = 'test'
workspace.Empty = nil
assert(not pcall(function() workspace.Value = 0/0 end))
assert(not pcall(function() workspace.Value = {} end))
assert(not pcall(function() workspace.Value = workspace end))
assert(not pcall(function() workspace.Value = Vector2.one end))
`);
complete('scalar writes', scalarWrites);
assert.deepEqual(scalarWrites.calls.filter(call => call.op === 'set').map(call => call.args), [[true], ['test'], [null]]);

const caps = await run('GetDescendants bounds', 'workspace:GetDescendants()', {
    rpc: call => {
        if (call.op === 'root') return mock(call);
        if (call.op === 'children') return {ok:true,value:[tag(call.ref + 1, 'Child', 'Folder')]};
        return mock(call);
    },
});
failed('GetDescendants bounds', caps, /256 child queries/);
assert.equal(caps.calls.filter(call => call.op === 'children').length, 256);

const cycle = await run('GetDescendants cycles', 'assert(#workspace:GetDescendants() == 1)', {
    rpc: call => {
        if (call.op === 'root') return mock(call);
        if (call.op === 'children') return {ok:true,value:[tag(call.ref === 2 ? 4 : 2, 'Cycle', 'Folder')]};
        return mock(call);
    },
});
complete('GetDescendants cycles', cycle);

const unitFile = testDirectory + '/contract-unit-worker.mjs';
await writeFile(unitFile, `import { parentPort } from 'node:worker_threads';
globalThis.self = {
    postMessage: message => parentPort.postMessage(message),
    addEventListener: (kind, callback) => parentPort.on(kind, data => callback({data})),
};
const LuauState = {
    async createAsync(env) {
        const rpc = env.__syntax_rpc, wait = env.__syntax_wait, output = env.print;
        return {
            env: {set(name) {delete env[name]; return true}}, destroy() {},
            loadstring(source, name) {
                if (name === '=syntax-bootstrap') return async () => [async scenario => {
                    if (scenario === 'pending') {
                        const results = await Promise.all(Array.from({length:65}, () => rpc('get',1,'Name')));
                        output(String(results.filter(result => result.includes('Too many pending')).length));
                    } else if (scenario === 'waits') {
                        const results = await Promise.all(Array.from({length:65}, () => wait(0)));
                        output(String(results.filter(result => result === -1).length));
                    } else if (scenario === 'invalid') {
                        const calls = [
                            ['evil',1,'Name'], ['get',-1,'Name'], ['get',1.1,'Name'], ['get',Infinity,'Name'],
                            ['get',1,''], ['get',1,'x'.repeat(257)], ['get',1,{}], ['get',1,'Name',1],
                            ['root',1,'game'], ['root',0,'other'], ['children',1,'x'], ['parent',1,'',1],
                            ['find',1,'Child',1], ['set',1,'Value',{}], ['set',1,'Value',undefined],
                            ['set',1,'Value',NaN], ['set',1,'Value',1,2], ['set',1,'Value',1,2,true],
                            ['set',1,'Value','x'.repeat(4097)],
                        ];
                        for (const call of calls) {
                            if (!(await rpc(...call)).includes('["ok"]=false')) throw new Error('Invalid call accepted');
                        }
                        output(String(calls.length));
                    } else if (scenario === 'requests') {
                        let last;
                        for (let i=0; i<8193; i++) last = await rpc('get',1,'Name');
                        output(String(last.includes('request limit exceeded')));
                    }
                }];
                return source;
            },
        };
    },
};
${workerCode}
`);
const pendingCap = await run('64 pending RPCs', 'pending', {file:unitFile, rpc: call => new Promise(resolve => setTimeout(() => resolve(mock(call)), 50))});
complete('64 pending RPCs', pendingCap);
assert.equal(pendingCap.calls.length, 64);
assert.deepEqual(output(pendingCap).map(row => row.text), ['1']);
const waitCap = await run('64 pending waits', 'waits', {file:unitFile});
complete('64 pending waits', waitCap);
assert.deepEqual(output(waitCap).map(row => row.text), ['1']);
const invalidCalls = await run('primitive RPC input validation', 'invalid', {file:unitFile});
complete('primitive RPC input validation', invalidCalls);
assert.equal(invalidCalls.calls.length, 0);
assert.deepEqual(output(invalidCalls).map(row => row.text), ['19']);
const requestCap = await run('8192 RPC budget', 'requests', {file:unitFile});
complete('8192 RPC budget', requestCap);
assert.equal(requestCap.calls.length, 8192);
assert.deepEqual(output(requestCap).map(row => row.text), ['true']);

failed('64 MiB allocation cap', await run('64 MiB allocation cap', 'local t=table.create(10000000, 1); print(#t)'), /memory|alloc|abort/i);
failed('invalid bootstrap runner', await run('invalid bootstrap runner', '', {bootstrapText:'return 123'}), /sandbox runner/);
failed('invalid bootstrap compile', await run('invalid bootstrap compile', '', {bootstrapText:'local = invalid'}), /Expected|identifier/);
failed('invalid source type', await run('invalid source type', null), /not a string/);

const noMetadata = await run('optional instance metadata', `
local child = workspace:FindFirstChild('Block')
assert(child.Name == 'Block' and child.ClassName == 'Part')
assert(child.Parent == workspace)
assert(game:GetService('Workspace') == workspace)
assert(child:GetFullName() == 'Workspace.Block')
assert(child:IsDescendantOf(game))
assert(workspace:FindFirstChildWhichIsA('BasePart') == child)
assert(#game:GetService('Players'):GetPlayers() == 0)
`, {rpc: call => {
    const response = mock(call);
    if (response.value?.kind === 'instance') return {ok:true,value:{kind:'instance',ref:response.value.ref}};
    return response;
}});
complete('optional instance metadata', noMetadata);

const infiniteWorker = new Worker(pathToFileURL(workerFile));
const infiniteMessages = [];
try {
    await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Infinite-loop worker did not start')), 12000);
        infiniteWorker.on('error', reject);
        infiniteWorker.on('message', message => {
            infiniteMessages.push(message);
            if (message.type === 'output') {
                clearTimeout(timer);
                setTimeout(resolve, 40);
            }
        });
        infiniteWorker.postMessage({type:'run',job:'0123456789abcdef0123456789abcdef',source:"print('loop start'); while true do end",bootstrap});
    });
} finally {
    await infiniteWorker.terminate();
}
assert.equal(infiniteMessages.filter(message => ['complete','error'].includes(message.type)).length, 0);
passed++;
console.log('PASS UI-style termination of infinite loop, no fabricated completion');

console.log(`All ${passed} checks passed.`);
} finally {
    await rm(testDirectory, { recursive: true, force: true });
    process.removeListener('exit', cleanupOnExit);
}
