-- Realtime Streamer Helper: arranque automatico desde OBS.
--
-- Al abrir OBS arranca el servidor (opcional), al iniciar la transmision inicia la sesion del piloto
-- y al detenerla la cierra y exporta los datos. Todo corre en segundo plano con obs_hook.ps1,
-- sin ventanas de consola y sin bloquear OBS.

local obs = obslua
local ffi = require("ffi")

ffi.cdef [[
    int MultiByteToWideChar(unsigned int cp, unsigned long flags, const char *src, int srclen, wchar_t *dst, int dstlen);
    void *ShellExecuteW(void *hwnd, const wchar_t *op, const wchar_t *file, const wchar_t *params, const wchar_t *dir, int show);
]]
local shell32 = ffi.load("shell32")
local CP_UTF8 = 65001
local SW_HIDE = 0

local condicion = "B"
local url = "http://127.0.0.1:8000"
local arrancar_con_obs = true

local function wide(texto)
    local n = ffi.C.MultiByteToWideChar(CP_UTF8, 0, texto, -1, nil, 0)
    local buf = ffi.new("wchar_t[?]", n)
    ffi.C.MultiByteToWideChar(CP_UTF8, 0, texto, -1, buf, n)
    return buf
end

local function lanzar(accion)
    local hook = script_path() .. "obs_hook.ps1"
    local params = string.format(
        '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%s" -Accion %s -Condicion %s -Url %s',
        hook, accion, condicion, url)
    local r = shell32.ShellExecuteW(nil, wide("open"), wide("powershell.exe"), wide(params), nil, SW_HIDE)
    if tonumber(ffi.cast("intptr_t", r)) <= 32 then
        obs.script_log(obs.LOG_WARNING, "Streamer Helper: no pude lanzar obs_hook.ps1 (" .. accion .. ")")
    else
        obs.script_log(obs.LOG_INFO, "Streamer Helper: " .. accion .. " (condicion " .. condicion .. ")")
    end
end

local function on_event(event)
    if event == obs.OBS_FRONTEND_EVENT_STREAMING_STARTED then
        lanzar("iniciar")
    elseif event == obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED then
        lanzar("detener")
    end
end

function script_description()
    return "Realtime Streamer Helper\n\n" ..
        "Al iniciar la transmision arranca el servidor (si hace falta) e inicia la sesion del piloto. " ..
        "Al detenerla, cierra la sesion y exporta los datos.\n\n" ..
        "Las sugerencias se ven en el dock 'Streamer Helper' (Docks > Custom Browser Docks). " ..
        "Registro: Realtime_Streamer_Helper\\logs\\obs_hook.log"
end

function script_properties()
    local props = obs.obs_properties_create()
    local lista = obs.obs_properties_add_list(props, "condicion", "Condicion del piloto",
        obs.OBS_COMBO_TYPE_LIST, obs.OBS_COMBO_FORMAT_STRING)
    obs.obs_property_list_add_string(lista, "B: con sugerencias", "B")
    obs.obs_property_list_add_string(lista, "A: solo registro", "A")
    obs.obs_properties_add_text(props, "url", "URL del servidor", obs.OBS_TEXT_DEFAULT)
    obs.obs_properties_add_bool(props, "arrancar_con_obs", "Arrancar el servidor al abrir OBS")
    return props
end

function script_defaults(settings)
    obs.obs_data_set_default_string(settings, "condicion", "B")
    obs.obs_data_set_default_string(settings, "url", "http://127.0.0.1:8000")
    obs.obs_data_set_default_bool(settings, "arrancar_con_obs", true)
end

function script_update(settings)
    local c = obs.obs_data_get_string(settings, "condicion")
    condicion = (c == "A") and "A" or "B"
    local u = obs.obs_data_get_string(settings, "url")
    if u:match("^https?://[%w%.%-]+:?%d*$") then url = u end
    arrancar_con_obs = obs.obs_data_get_bool(settings, "arrancar_con_obs")
end

function script_load(settings)
    script_update(settings)
    obs.obs_frontend_add_event_callback(on_event)
    if arrancar_con_obs then lanzar("servidor") end
end
