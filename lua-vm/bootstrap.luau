local hostRpc = __syntax_rpc
local hostWait = __syntax_wait
local hostPrint = print
local hostWarn = warn
local builtinType = type
local builtinTypeof = typeof or type
local builtinError = error
local builtinTostring = tostring
local builtinSetfenv = setfenv
local environment = getfenv()
local math = math
local string = string
local table = table
local pairs = pairs
local ipairs = ipairs
local tonumber = tonumber
local newproxy = newproxy
local getmetatable = getmetatable
local setmetatable = setmetatable
local clock = os.clock
local pack = table.pack
local unpackValues = table.unpack
local concat = table.concat
local finiteLimit = math.huge
local MAX_INSTANCES = 4096
local MAX_DESCENDANTS = 2048
local MAX_TRAVERSAL_CALLS = 256
local instances = {}
local references = {}
local instanceCount = 0
local typed = setmetatable({}, { __mode = "k" })
local roots = {}
local wrapInstance
local decodeValue
local resolve
local instanceIndex
local instanceWrite
local instanceEqual
local methods = {}

local function fail(message)
    builtinError(message, 3)
end

local function finite(value, label)
    if builtinType(value) ~= "number" or value ~= value or math.abs(value) == finiteLimit then
        fail((label or "Value") .. " must be a finite number")
    end
    return value
end

local function argumentString(value, label)
    if builtinType(value) ~= "string" or #value == 0 or #value > 256 then
        fail((label or "Name") .. " must be a nonempty string of at most 256 bytes")
    end
    return value
end

local function positiveRef(value)
    return builtinType(value) == "number" and value >= 1 and value <= 9007199254740991 and value % 1 == 0
end

local function readLiteral(source)
    if builtinType(source) ~= "string" or #source > 131072 or string.sub(source, 1, 7) ~= "return " then
        fail("Invalid external response literal")
    end
    local position = 8
    local nodes = 0
    local parse
    local function expect(token)
        if string.sub(source, position, position + #token - 1) ~= token then
            fail("Malformed external response literal")
        end
        position += #token
    end
    local function quoted()
        expect('"')
        local result = {}
        local start = position
        while position <= #source do
            local char = string.sub(source, position, position)
            if char == '"' then
                result[#result + 1] = string.sub(source, start, position - 1)
                position += 1
                return concat(result)
            elseif char == "\\" then
                result[#result + 1] = string.sub(source, start, position - 1)
                position += 1
                local escaped = string.sub(source, position, position)
                if escaped == '"' or escaped == "\\" then
                    result[#result + 1] = escaped
                    position += 1
                else
                    local digits = string.sub(source, position, position + 2)
                    local byte = tonumber(digits)
                    if #digits ~= 3 or not string.match(digits, "^%d%d%d$") or not byte or byte > 255 then
                        fail("Malformed external string escape")
                    end
                    result[#result + 1] = string.char(byte)
                    position += 3
                end
                start = position
            else
                local byte = string.byte(source, position)
                if byte < 32 or byte > 126 then fail("Unescaped external string byte") end
                position += 1
            end
        end
        fail("Unterminated external string")
    end
    parse = function(depth)
        nodes += 1
        if depth > 16 or nodes > 8192 then fail("External response is too complex") end
        local char = string.sub(source, position, position)
        if char == '"' then return quoted() end
        if char == "{" then
            position += 1
            local result = {}
            if string.sub(source, position, position) ~= "}" then
                while true do
                    expect("[")
                    local key = parse(depth + 1)
                    if builtinType(key) ~= "string" and builtinType(key) ~= "number" then
                        fail("Invalid external table key")
                    end
                    expect("]=")
                    result[key] = parse(depth + 1)
                    if string.sub(source, position, position) ~= "," then break end
                    position += 1
                end
            end
            expect("}")
            return result
        end
        for token, value in pairs({ ["true"] = true, ["false"] = false }) do
            if string.sub(source, position, position + #token - 1) == token then
                position += #token
                return value
            end
        end
        if string.sub(source, position, position + 2) == "nil" then
            position += 3
            return nil
        end
        local start = position
        while position <= #source and string.match(string.sub(source, position, position), "[%d%.eE%+%-]") do
            position += 1
        end
        if position == start then fail("Invalid external literal token") end
        return finite(tonumber(string.sub(source, start, position - 1)), "External number")
    end
    local result = parse(0)
    if position ~= #source + 1 then fail("Unexpected external response suffix") end
    return result
end

local function request(op, ref, key, ...)
    local response = readLiteral(hostRpc(op, ref, key, ...))
    if builtinType(response) ~= "table" or builtinType(response.ok) ~= "boolean" then
        fail("Invalid external RPC envelope")
    end
    if not response.ok then
        fail(builtinType(response.error) == "string" and response.error or "External operation failed")
    end
    return response.value
end

local function printValues(callback, ...)
    local values = pack(...)
    local parts = {}
    local length = 0
    for index = 1, values.n do
        local text = builtinTostring(values[index])
        if index > 1 then
            parts[#parts + 1] = "\t"
            length += 1
        end
        parts[#parts + 1] = string.sub(text, 1, math.max(0, 65536 - length))
        length += #text
        if length >= 65536 then break end
    end
    callback(concat(parts))
end

print = function(...) printValues(hostPrint, ...) end
warn = function(...) printValues(hostWarn, ...) end

local function boundedWait(seconds)
    if seconds == nil then seconds = 1 / 30 end
    finite(seconds, "Delay")
    if seconds < 0 or seconds > 1 then fail("Delay must be between 0 and 1 second") end
    local elapsed = hostWait(seconds)
    if builtinType(elapsed) ~= "number" or elapsed < 0 then fail("External wait is unavailable or busy") end
    return elapsed
end

local function library(name, values)
    return table.freeze(setmetatable(values, table.freeze({
        __index = function(_, key) fail(name .. "." .. builtinTostring(key) .. " is not supported by the external VM") end,
    })))
end

wait = boundedWait
task = library("task", { wait = boundedWait })

local function typeInfo(value, kind)
    local info = typed[value]
    if not info or info.kind ~= kind then fail("Expected " .. kind) end
    return info
end

local function components(value, count)
    if builtinType(value) ~= "table" or #value ~= count then fail("Invalid external component count") end
    local result = {}
    for index = 1, count do result[index] = finite(value[index], "Component") end
    for key in pairs(value) do
        if builtinType(key) ~= "number" or key % 1 ~= 0 or key < 1 or key > count then
            fail("Invalid external component array")
        end
    end
    return result
end

local makeTyped
local typeMethods = { Vector3 = {}, Vector2 = {}, Color3 = {}, CFrame = {} }
local dimensions = { Vector3 = 3, Vector2 = 2, Color3 = 3, CFrame = 12 }
local axes = { X = 1, Y = 2, Z = 3, x = 1, y = 2, z = 3 }
local colorAxes = { R = 1, G = 2, B = 3, r = 1, g = 2, b = 3 }

local function vectorOperation(left, right, operation)
    local leftInfo = typed[left]
    local rightInfo = typed[right]
    local info = leftInfo or rightInfo
    if not info or (info.kind ~= "Vector3" and info.kind ~= "Vector2") then
        fail("Arithmetic is supported only for Vector2 and Vector3")
    end
    local kind = info.kind
    if leftInfo and leftInfo.kind ~= kind or rightInfo and rightInfo.kind ~= kind then
        fail("Vector types must match")
    end
    if (operation == "add" or operation == "sub") and (not leftInfo or not rightInfo) then
        fail("Vector addition and subtraction require two matching vectors")
    end
    if not leftInfo then
        finite(left, "Scalar")
        if operation ~= "mul" then fail("A vector must be the left operand") end
    end
    if not rightInfo then finite(right, "Scalar") end
    local result = {}
    for index = 1, dimensions[kind] do
        local a = leftInfo and leftInfo.value[index] or left
        local b = rightInfo and rightInfo.value[index] or right
        if operation == "add" then result[index] = a + b
        elseif operation == "sub" then result[index] = a - b
        elseif operation == "mul" then result[index] = a * b
        else
            if b == 0 then fail("Vector division by zero") end
            result[index] = a / b
        end
    end
    return makeTyped(kind, result)
end

local function typedIndex(value, key)
    local info = typed[value]
    local kind = info.kind
    local values = info.value
    if kind == "Vector3" or kind == "Vector2" then
        local axis = axes[key]
        if axis and axis <= dimensions[kind] then return values[axis] end
        if key == "Magnitude" or key == "Unit" then
            local sum = 0
            for _, component in ipairs(values) do sum += component * component end
            local magnitude = finite(math.sqrt(sum), "Magnitude")
            if key == "Magnitude" then return magnitude end
            if magnitude == 0 then fail("Cannot normalize a zero vector") end
            local result = {}
            for index, component in ipairs(values) do result[index] = component / magnitude end
            return makeTyped(kind, result)
        end
    elseif kind == "Color3" then
        local axis = colorAxes[key]
        if axis then return values[axis] end
    else
        if key == "Position" or key == "p" then return makeTyped("Vector3", { values[1], values[2], values[3] }) end
        if key == "X" then return values[1] end
        if key == "Y" then return values[2] end
        if key == "Z" then return values[3] end
        if key == "RightVector" then return makeTyped("Vector3", { values[4], values[7], values[10] }) end
        if key == "UpVector" then return makeTyped("Vector3", { values[5], values[8], values[11] }) end
        if key == "LookVector" then return makeTyped("Vector3", { -values[6], -values[9], -values[12] }) end
    end
    local method = typeMethods[kind][key]
    if method then return method end
    fail(kind .. "." .. builtinTostring(key) .. " is not supported by the external VM")
end

local function typedEqual(left, right)
    local a, b = typed[left], typed[right]
    if not a or not b or a.kind ~= b.kind then return false end
    for index, component in ipairs(a.value) do
        if b.value[index] ~= component then return false end
    end
    return true
end

makeTyped = function(kind, value)
    local data = components(value, dimensions[kind])
    local proxy = newproxy(true)
    local meta = getmetatable(proxy)
    typed[proxy] = { kind = kind, value = data }
    meta.__index = typedIndex
    meta.__newindex = function() fail(kind .. " values are immutable") end
    meta.__metatable = kind
    meta.__eq = typedEqual
    meta.__tostring = function() return concat(data, ", ") end
    meta.__add = function(a, b) return vectorOperation(a, b, "add") end
    meta.__sub = function(a, b) return vectorOperation(a, b, "sub") end
    meta.__mul = function(a, b) return vectorOperation(a, b, "mul") end
    meta.__div = function(a, b) return vectorOperation(a, b, "div") end
    meta.__unm = function(a) return vectorOperation(a, -1, "mul") end
    return proxy
end

for _, kind in ipairs({ "Vector2", "Vector3" }) do
    local vectorKind = kind
    typeMethods[vectorKind].Dot = function(self, other)
        local left = typeInfo(self, vectorKind).value
        local right = typeInfo(other, vectorKind).value
        local sum = 0
        for index, component in ipairs(left) do sum += component * right[index] end
        return finite(sum, "Dot product")
    end
    typeMethods[vectorKind].Lerp = function(self, other, alpha)
        typeInfo(self, vectorKind)
        typeInfo(other, vectorKind)
        finite(alpha, "Alpha")
        return self + (other - self) * alpha
    end
    for _, operation in ipairs({ "Min", "Max" }) do
        local operationName = operation
        typeMethods[vectorKind][operationName] = function(self, ...)
            local first = typeInfo(self, vectorKind).value
            local result = table.clone(first)
            local others = pack(...)
            for otherIndex = 1, others.n do
                local values = typeInfo(others[otherIndex], vectorKind).value
                for index, component in ipairs(values) do
                    result[index] = operationName == "Min" and math.min(result[index], component) or math.max(result[index], component)
                end
            end
            return makeTyped(vectorKind, result)
        end
    end
end

for operation, transform in pairs({
    Abs = math.abs,
    Ceil = math.ceil,
    Floor = math.floor,
    Sign = function(value) return value > 0 and 1 or value < 0 and -1 or 0 end,
}) do
    local operationTransform = transform
    typeMethods.Vector3[operation] = function(self)
        local value = typeInfo(self, "Vector3").value
        return makeTyped("Vector3", { operationTransform(value[1]), operationTransform(value[2]), operationTransform(value[3]) })
    end
end

typeMethods.Vector3.Angle = function(self, other)
    local a = typeInfo(self, "Vector3").value
    local b = typeInfo(other, "Vector3").value
    -- Scale before squaring so large finite components cannot overflow.
    local aScale = math.max(math.abs(a[1]), math.abs(a[2]), math.abs(a[3]))
    local bScale = math.max(math.abs(b[1]), math.abs(b[2]), math.abs(b[3]))
    if aScale == 0 or bScale == 0 then return 0 end
    local ax, ay, az = a[1] / aScale, a[2] / aScale, a[3] / aScale
    local bx, by, bz = b[1] / bScale, b[2] / bScale, b[3] / bScale
    local aSquared = ax * ax + ay * ay + az * az
    local bSquared = bx * bx + by * by + bz * bz
    if aScale < 1e-12 / math.sqrt(aSquared) or bScale < 1e-12 / math.sqrt(bSquared) then return 0 end
    local cosine = (ax * bx + ay * by + az * bz) / math.sqrt(aSquared * bSquared)
    return finite(math.acos(math.clamp(cosine, -1, 1)), "Angle")
end

typeMethods.Vector3.FuzzyEq = function(self, other, epsilon)
    local a = typeInfo(self, "Vector3").value
    local b = typeInfo(other, "Vector3").value
    if epsilon == nil then epsilon = 1e-5 end
    finite(epsilon, "Epsilon")
    if epsilon < 0 then fail("Epsilon must be nonnegative") end
    for index, component in ipairs(a) do
        if math.abs(component - b[index]) > epsilon then return false end
    end
    return true
end

typeMethods.Vector3.Cross = function(self, other)
    local a = typeInfo(self, "Vector3").value
    local b = typeInfo(other, "Vector3").value
    return makeTyped("Vector3", { a[2] * b[3] - a[3] * b[2], a[3] * b[1] - a[1] * b[3], a[1] * b[2] - a[2] * b[1] })
end

typeMethods.Vector2.Cross = function(self, other)
    local a = typeInfo(self, "Vector2").value
    local b = typeInfo(other, "Vector2").value
    return finite(a[1] * b[2] - a[2] * b[1], "Cross product")
end

typeMethods.Color3.Lerp = function(self, other, alpha)
    local a = typeInfo(self, "Color3").value
    local b = typeInfo(other, "Color3").value
    finite(alpha, "Alpha")
    return makeTyped("Color3", { a[1] + (b[1] - a[1]) * alpha, a[2] + (b[2] - a[2]) * alpha, a[3] + (b[3] - a[3]) * alpha })
end

typeMethods.Color3.ToHSV = function(self)
    local value = typeInfo(self, "Color3").value
    local r, g, b = value[1], value[2], value[3]
    local high, low = math.max(r, g, b), math.min(r, g, b)
    local delta = high - low
    local hue = 0
    if delta ~= 0 then
        if high == r then hue = ((g - b) / delta) % 6
        elseif high == g then hue = (b - r) / delta + 2
        else hue = (r - g) / delta + 4 end
        hue /= 6
    end
    return hue, high == 0 and 0 or delta / high, high
end

typeMethods.CFrame.GetComponents = function(self)
    return unpackValues(typeInfo(self, "CFrame").value, 1, 12)
end

local function optionalNumber(value)
    if value == nil then return 0 end
    return finite(value, "Component")
end

Vector3 = library("Vector3", {
    new = function(x, y, z) return makeTyped("Vector3", { optionalNumber(x), optionalNumber(y), optionalNumber(z) }) end,
    zero = makeTyped("Vector3", { 0, 0, 0 }),
    one = makeTyped("Vector3", { 1, 1, 1 }),
    xAxis = makeTyped("Vector3", { 1, 0, 0 }),
    yAxis = makeTyped("Vector3", { 0, 1, 0 }),
    zAxis = makeTyped("Vector3", { 0, 0, 1 }),
})
Vector2 = library("Vector2", {
    new = function(x, y) return makeTyped("Vector2", { optionalNumber(x), optionalNumber(y) }) end,
    zero = makeTyped("Vector2", { 0, 0 }),
    one = makeTyped("Vector2", { 1, 1 }),
    xAxis = makeTyped("Vector2", { 1, 0 }),
    yAxis = makeTyped("Vector2", { 0, 1 }),
})
Color3 = library("Color3", {
    new = function(r, g, b) return makeTyped("Color3", { optionalNumber(r), optionalNumber(g), optionalNumber(b) }) end,
    fromRGB = function(r, g, b)
        local values = { finite(r, "Red"), finite(g, "Green"), finite(b, "Blue") }
        for index, value in ipairs(values) do
            if value < 0 or value > 255 then fail("RGB components must be between 0 and 255") end
            values[index] = value / 255
        end
        return makeTyped("Color3", values)
    end,
    fromHSV = function(h, s, v)
        finite(h, "Hue")
        finite(s, "Saturation")
        finite(v, "Value")
        if s <= 0 then return makeTyped("Color3", { v, v, v }) end
        local sector = (h - math.floor(h)) * 6
        local index = math.floor(sector)
        local fraction = sector - index
        local p = v * (1 - s)
        local q = v * (1 - s * fraction)
        local t = v * (1 - s * (1 - fraction))
        index %= 6
        if index == 0 then return makeTyped("Color3", { v, t, p }) end
        if index == 1 then return makeTyped("Color3", { q, v, p }) end
        if index == 2 then return makeTyped("Color3", { p, v, t }) end
        if index == 3 then return makeTyped("Color3", { p, q, v }) end
        if index == 4 then return makeTyped("Color3", { t, p, v }) end
        return makeTyped("Color3", { v, p, q })
    end,
})
CFrame = table.freeze(setmetatable({}, table.freeze({
    __index = function(_, key) fail("CFrame." .. builtinTostring(key) .. " construction is not supported; native CFrames are read-only") end,
})))

typeof = function(value)
    if instances[value] then return "Instance" end
    local info = typed[value]
    return info and info.kind or builtinTypeof(value)
end

local function createInstance(info)
    instanceCount += 1
    if instanceCount > MAX_INSTANCES then fail("External instance proxy limit exceeded") end
    local proxy = newproxy(true)
    local meta = getmetatable(proxy)
    instances[proxy] = info
    meta.__index = function(self, key) return instanceIndex(self, key) end
    meta.__newindex = function(self, key, value) return instanceWrite(self, key, value) end
    meta.__eq = instanceEqual
    meta.__tostring = function() return info.name or info.class or info.root or "Instance" end
    meta.__metatable = "Instance"
    return proxy
end

local function updateInfo(info, tag)
    if tag.kind ~= "instance" or not positiveRef(tag.ref)
        or tag.name ~= nil and builtinType(tag.name) ~= "string"
        or tag.class ~= nil and (builtinType(tag.class) ~= "string" or #tag.class == 0) then
        fail("Invalid external instance tag")
    end
    if info.ref and info.ref ~= tag.ref then fail("External root reference changed during the run") end
    info.ref = tag.ref
    if tag.name ~= nil then info.name = tag.name end
    if tag.class ~= nil then info.class = tag.class end
end

wrapInstance = function(tag)
    if builtinType(tag) ~= "table" then fail("Expected an external instance tag") end
    local info = {}
    updateInfo(info, tag)
    local proxy = references[info.ref]
    if not proxy and info.class == "Workspace" then proxy = roots.workspace end
    if not proxy and info.class == "DataModel" then proxy = roots.game end
    if proxy then updateInfo(instances[proxy], tag)
    else proxy = createInstance(info) end
    references[info.ref] = proxy
    return proxy
end

resolve = function(proxy)
    local info = instances[proxy]
    if not info then fail("Expected an Instance receiver") end
    if not info.ref then
        local tag = request("root", 0, info.root)
        if builtinType(tag) ~= "table" then fail("External root is unavailable") end
        updateInfo(info, tag)
        references[info.ref] = references[info.ref] or proxy
    end
    return info.ref, info
end

instanceEqual = function(a, b)
    if not instances[a] or not instances[b] then return false end
    return resolve(a) == resolve(b)
end

decodeValue = function(value, depth)
    depth = depth or 0
    if depth > 16 then fail("External value nesting limit exceeded") end
    if builtinType(value) ~= "table" then return value end
    if value.kind == "instance" then return wrapInstance(value) end
    local kinds = { vector3 = "Vector3", vector2 = "Vector2", color3 = "Color3", cframe = "CFrame" }
    if value.kind ~= nil then
        local kind = kinds[value.kind]
        if not kind then fail("Unsupported external value type: " .. builtinTostring(value.kind)) end
        return makeTyped(kind, value.value)
    end
    local result = {}
    for key, item in pairs(value) do result[key] = decodeValue(item, depth + 1) end
    return result
end

local function childList(proxy)
    local value = request("children", resolve(proxy), "")
    if builtinType(value) ~= "table" or #value > MAX_INSTANCES then fail("Invalid or oversized external child list") end
    local result = {}
    local count = #value
    for key in pairs(value) do
        if builtinType(key) ~= "number" or key % 1 ~= 0 or key < 1 or key > count then
            fail("Invalid external child array")
        end
    end
    for index = 1, count do result[index] = wrapInstance(value[index]) end
    return result
end

local function childClass(proxy)
    local _, info = resolve(proxy)
    return info.class or proxy.ClassName
end

methods.GetChildren = childList
methods.GetDescendants = function(self)
    local rootRef = resolve(self)
    local seen = { [rootRef] = true }
    local queue = { self }
    local result = {}
    local cursor = 1
    while cursor <= #queue do
        if cursor > MAX_TRAVERSAL_CALLS then fail("GetDescendants exceeds 256 child queries") end
        for _, child in ipairs(childList(queue[cursor])) do
            local ref = resolve(child)
            if not seen[ref] then
                if #result >= MAX_DESCENDANTS then fail("GetDescendants exceeds 2048 instances") end
                seen[ref] = true
                result[#result + 1] = child
                queue[#queue + 1] = child
            end
        end
        cursor += 1
    end
    return result
end

methods.FindFirstChild = function(self, name, recursive)
    argumentString(name)
    if recursive == nil then recursive = false end
    if builtinType(recursive) ~= "boolean" then fail("Recursive must be a boolean") end
    local value = request("find", resolve(self), name, recursive)
    if value == nil then return nil end
    return wrapInstance(value)
end

methods.FindFirstChildOfClass = function(self, class)
    argumentString(class, "Class")
    for _, child in ipairs(childList(self)) do
        if childClass(child) == class then return child end
    end
    return nil
end

local inheritance = {
    Instance = false, ServiceProvider = "Instance", DataModel = "ServiceProvider",
    PVInstance = "Instance", Model = "PVInstance", WorldRoot = "Model", Workspace = "WorldRoot",
    BasePart = "PVInstance", FormFactorPart = "BasePart", Part = "FormFactorPart",
    WedgePart = "FormFactorPart", CornerWedgePart = "BasePart", TrussPart = "BasePart",
    TriangleMeshPart = "BasePart", MeshPart = "TriangleMeshPart", PartOperation = "TriangleMeshPart",
    UnionOperation = "PartOperation", NegateOperation = "PartOperation", IntersectOperation = "PartOperation",
    SpawnLocation = "Part", Seat = "Part", VehicleSeat = "BasePart", Terrain = "BasePart",
    Folder = "Instance", Camera = "Instance", Humanoid = "Instance", Player = "Instance",
    Accoutrement = "Instance", Accessory = "Accoutrement",
    Players = "Instance", Lighting = "Instance", ReplicatedStorage = "Instance",
    ServerStorage = "Instance", ReplicatedFirst = "Instance", SoundService = "Instance",
    RunService = "Instance", UserInputService = "Instance", Teams = "Instance", Team = "Instance",
    ValueBase = "Instance", BoolValue = "ValueBase", NumberValue = "ValueBase", IntValue = "ValueBase",
    StringValue = "ValueBase", ObjectValue = "ValueBase", Vector3Value = "ValueBase", CFrameValue = "ValueBase",
    Color3Value = "ValueBase", LuaSourceContainer = "Instance", BaseScript = "LuaSourceContainer",
    Script = "BaseScript", LocalScript = "Script", ModuleScript = "LuaSourceContainer",
}

local function classIsA(actual, class)
    if actual == class or class == "Instance" then return true end
    if inheritance[actual] == nil then
        if class == "Humanoid" or class == "Player" then return false end
        fail("IsA inheritance is unavailable for class " .. actual .. " when checking " .. class)
    end
    while actual do
        if actual == class then return true end
        actual = inheritance[actual]
    end
    return false
end

methods.IsA = function(self, class)
    argumentString(class, "Class")
    return classIsA(self.ClassName, class)
end

methods.FindFirstChildWhichIsA = function(self, class, recursive)
    argumentString(class, "Class")
    if recursive == nil then recursive = false end
    if builtinType(recursive) ~= "boolean" then fail("Recursive must be a boolean") end
    local seen = { [resolve(self)] = true }
    local queue = { self }
    local cursor = 1
    local count = 0
    while cursor <= #queue do
        if cursor > MAX_TRAVERSAL_CALLS then fail("FindFirstChildWhichIsA exceeds 256 child queries") end
        for _, child in ipairs(childList(queue[cursor])) do
            local ref = resolve(child)
            if not seen[ref] then
                if recursive and count >= MAX_DESCENDANTS then fail("FindFirstChildWhichIsA exceeds 2048 instances") end
                seen[ref] = true
                count += 1
                if classIsA(childClass(child), class) then return child end
                if recursive then queue[#queue + 1] = child end
            end
        end
        cursor += 1
    end
    return nil
end

methods.GetPlayers = function(self)
    resolve(self)
    if self.ClassName ~= "Players" then fail("GetPlayers requires a Players receiver") end
    local result = {}
    for _, child in ipairs(childList(self)) do
        if childClass(child) == "Player" then result[#result + 1] = child end
    end
    return result
end

methods.GetFullName = function(self)
    local current = self
    local names = {}
    local seen = {}
    for _ = 1, MAX_TRAVERSAL_CALLS do
        local ref = resolve(current)
        if seen[ref] then fail("GetFullName encountered a parent cycle") end
        seen[ref] = true
        names[#names + 1] = current.Name
        local parent = current.Parent
        if parent == nil or parent.ClassName == "DataModel" then
            for left = 1, math.floor(#names / 2) do
                local right = #names - left + 1
                names[left], names[right] = names[right], names[left]
            end
            return concat(names, ".")
        end
        current = parent
    end
    fail("GetFullName exceeds 256 parent queries")
end

methods.IsDescendantOf = function(self, ancestor)
    local target = resolve(ancestor)
    local seen = { [resolve(self)] = true }
    local current = self
    for _ = 1, MAX_TRAVERSAL_CALLS do
        local parent = current.Parent
        if parent == nil then return false end
        local ref = resolve(parent)
        if seen[ref] then fail("IsDescendantOf encountered a parent cycle") end
        if ref == target then return true end
        seen[ref] = true
        current = parent
    end
    fail("IsDescendantOf exceeds 256 parent queries")
end

methods.GetService = function(self, name)
    argumentString(name, "Service name")
    local value = request("service", resolve(self), name)
    if value == nil then fail("External service is unavailable: " .. name) end
    return wrapInstance(value)
end

methods.WaitForChild = function(self, name, timeout)
    argumentString(name)
    if timeout == nil then timeout = 3 end
    finite(timeout, "Timeout")
    if timeout < 0 or timeout > 5 then fail("WaitForChild timeout must be between 0 and 5 seconds") end
    local start = clock()
    for _ = 1, 128 do
        local child = methods.FindFirstChild(self, name, false)
        if child then return child end
        local elapsed = clock() - start
        if elapsed >= timeout then return nil end
        boundedWait(math.min(0.05, timeout - elapsed))
    end
    fail("WaitForChild polling limit exceeded")
end

instanceIndex = function(self, key)
    argumentString(key, "Member")
    if methods[key] then return methods[key] end
    local ref, info = resolve(self)
    if key == "Parent" then
        local value = request("parent", ref, "")
        return value ~= nil and wrapInstance(value) or nil
    end
    local value = request("get", ref, key)
    if key == "Name" or key == "ClassName" then
        if builtinType(value) ~= "string" or key == "ClassName" and #value == 0 then
            fail("Invalid external " .. key)
        end
        if key == "Name" then info.name = value else info.class = value end
    end
    return decodeValue(value)
end

instanceWrite = function(self, key, value)
    argumentString(key, "Property")
    if methods[key] or key == "Parent" or key == "ClassName" then fail(key .. " is read-only in the external VM") end
    local ref = resolve(self)
    if instances[value] then
        if key ~= "CameraSubject" or self.ClassName ~= "Camera" then
            fail("Instance writes are supported only for Camera.CameraSubject")
        end
        local valueRef = resolve(value)
        request("set", ref, key, valueRef)
        return
    end
    if key == "CameraSubject" then fail("CameraSubject requires an Instance value") end
    local info = typed[value]
    if info then
        if info.kind ~= "Vector3" and info.kind ~= "Color3" then
            fail("External writes support scalar, Vector3, and Color3 values only")
        end
        request("set", ref, key, info.value[1], info.value[2], info.value[3])
    else
        local kind = builtinType(value)
        if kind ~= "nil" and kind ~= "boolean" and kind ~= "string" and kind ~= "number" then
            fail("External writes support scalar, Vector3, and Color3 values only")
        end
        if kind == "number" then finite(value, "Property") end
        request("set", ref, key, value)
    end
end

roots.game = createInstance({ root = "game" })
roots.workspace = createInstance({ root = "workspace" })
game = roots.game
workspace = roots.workspace
_G = environment
__syntax_rpc = nil
__syntax_wait = nil

return function(chunk)
    builtinSetfenv(chunk, environment)
    chunk()
end
