"""Simulador interactivo por consola de eventos en vivo para Realtime Streamer Helper.

Permite enviar ráfagas de chat, activar el VU-meter y emitir sugerencias al widget de OBS
de forma manual o automática mientras grabas tu video demostrativo.
"""

import sys
import time
import asyncio
from pathlib import Path

# Configurar stdout y stderr para UTF-8 en Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import httpx

BASE_URL = "http://127.0.0.1:8000"

DEMO_CHAT = [
    ("GamerPro_99", "¡Qué buena partida! Ese combo con la espada fue brutal 🔥"),
    ("Valkyria_88", "¿Vas a entrar a la mazmorra secreta hoy o lo dejas para mañana?"),
    ("PixelCat", "Llegando al directo. ¡Saludos desde Perú! 🎮"),
    ("SpeedyGonzales", "Ojo que la puerta de la izquierda tiene una emboscada"),
    ("Dev_Lucas", "La calidad de transmisión se ve increíble hoy a 1080p60"),
    ("NekoChan_", "¡Hola streamer! Apoyando con mi like 👍"),
]

DEMO_SUGGESTIONS = [
    ("¿En el chat alguno ya probó la espada de fuego o recomiendan seguir con el arco?", "rompehielos"),
    ("Pensando en voz alta: deberíamos farmear minerales antes de enfrentar al boss.", "ancla_narrativa"),
    ("Trivia para el chat: ¿alguien recuerda cuántos cofres dorados encontramos?", "trivia"),
]


async def check_server_health() -> bool:
    """Verifica si el servidor FastAPI está en ejecución en BASE_URL."""
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=1.5) as client:
            res = await client.get("/api/health")
            return res.status_code == 200
    except Exception:
        return False


async def send_simulated_chat(author: str, text: str) -> bool:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=3.0) as client:
        try:
            res = await client.post("/api/stream/demo/simulate-chat", json={"author": author, "text": text})
            if res.status_code == 200:
                print(f"💬 [CHAT] {author}: {text}")
                return True
            else:
                print(f"⚠️ Error al simular chat ({res.status_code}): {res.text}")
                return False
        except Exception as e:
            print(f"❌ Error de conexión con el servidor: {e}")
            return False


async def send_simulated_voice_pulse() -> bool:
    pulse_levels = [0.035, 0.065, 0.048, 0.022, 0.005]
    any_success = False
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=2.0) as client:
        print("🗣️ [AUDIO] Simulando habla del streamer (subiendo barra de VU-Meter)...")
        for level in pulse_levels:
            try:
                res = await client.post(
                    "/api/stream/demo/simulate-audio",
                    json={"rms": level, "is_speech": level >= 0.018}
                )
                if res.status_code == 200:
                    any_success = True
                await asyncio.sleep(0.12)
            except Exception:
                pass
    return any_success


async def send_simulated_obs_suggestion(texto: str, tipo: str) -> bool:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=3.0) as client:
        try:
            res = await client.post(
                "/api/stream/widget/test",
                json={"texto": texto, "tipo": tipo, "timeout": 15}
            )
            if res.status_code == 200:
                print(f"✨ [OBS WIDGET] Sugerencia enviada ({tipo}): {texto}")
                return True
            else:
                print(f"⚠️ Error al enviar sugerencia a OBS: {res.text}")
                return False
        except Exception as e:
            print(f"❌ Error de conexión con el servidor: {e}")
            return False


async def run_automated_loop(iterations: int = 5):
    print(f"\n🎬 Iniciando ciclo automático de demostración ({iterations} rondas)...")
    print("Asegúrate de tener abierta la pantalla de OBS y el panel web.\n")

    success_count = 0
    fail_count = 0

    for i in range(iterations):
        author, msg = DEMO_CHAT[i % len(DEMO_CHAT)]
        if await send_simulated_chat(author, msg):
            success_count += 1
        else:
            fail_count += 1
        await asyncio.sleep(2.0)

        if await send_simulated_voice_pulse():
            success_count += 1
        else:
            fail_count += 1
        await asyncio.sleep(2.0)

        if i % 2 == 1:
            sug_text, sug_tipo = DEMO_SUGGESTIONS[(i // 2) % len(DEMO_SUGGESTIONS)]
            if await send_simulated_obs_suggestion(sug_text, sug_tipo):
                success_count += 1
            else:
                fail_count += 1
            await asyncio.sleep(3.0)

    if fail_count > 0 and success_count == 0:
        print("\n❌ El ciclo no se pudo ejecutar: el servidor no está respondiendo en http://127.0.0.1:8000.")
        print("👉 Inicia primero el servidor en otra terminal con: python run.py\n")
    elif fail_count > 0:
        print(f"\n⚠️ Ciclo finalizado con advertencias: {success_count} eventos enviados, {fail_count} fallidos.")
    else:
        print("\n✅ Ciclo de demostración completado exitosamente.")


async def main():
    print("=" * 65)
    print("🎙️ SIMULADOR DE STREAMING EN VIVO - REALTIME STREAMER HELPER")
    print("=" * 65)

    is_online = await check_server_health()
    if is_online:
        print("🟢 Servidor detectado en línea en http://127.0.0.1:8000")
    else:
        print("🔴 AVISO: El servidor NO está en ejecución en http://127.0.0.1:8000.")
        print("   Para que las interfaces web y este simulador funcionen:")
        print("   1. Abre una terminal adicional y ejecuta: python run.py")
        print("   2. Abre http://localhost:8000/config en tu navegador")
        print("   3. Abre http://localhost:8000/widget en OBS Studio")
    print("-" * 65)
    print("Comandos disponibles:")
    print("  [1] Enviar un mensaje de chat simulado")
    print("  [2] Simular pulso de voz en el micrófono (activa VU-Meter)")
    print("  [3] Enviar sugerencia animada al widget de OBS Studio (15s)")
    print("  [4] Iniciar ciclo automático completo de 20 segundos para grabación")
    print("  [0] Salir")
    print("=" * 65)

    loop = asyncio.get_event_loop()

    while True:
        try:
            choice = await loop.run_in_executor(None, input, "\n👉 Selecciona una opción (1-4, 0 para salir): ")
            choice = choice.strip()

            if choice in ("1", "2", "3", "4"):
                if not await check_server_health():
                    print("\n❌ Error: El servidor principal está apagado.")
                    print("👉 Debes ejecutar 'python run.py' en otra ventana de terminal antes de enviar eventos.")
                    continue

            if choice == "1":
                author, text = DEMO_CHAT[int(time.time()) % len(DEMO_CHAT)]
                await send_simulated_chat(author, text)
            elif choice == "2":
                await send_simulated_voice_pulse()
            elif choice == "3":
                sug_text, sug_tipo = DEMO_SUGGESTIONS[int(time.time()) % len(DEMO_SUGGESTIONS)]
                await send_simulated_obs_suggestion(sug_text, sug_tipo)
            elif choice == "4":
                await run_automated_loop(iterations=4)
            elif choice == "0":
                print("Hasta pronto.")
                break
            else:
                print("Opción inválida. Elige entre 1, 2, 3, 4 o 0.")
        except (KeyboardInterrupt, EOFError):
            print("\nFinalizando simulador.")
            break


if __name__ == "__main__":
    asyncio.run(main())
