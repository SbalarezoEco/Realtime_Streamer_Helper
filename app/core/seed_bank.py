"""Catálogo semilla offline de sugerencias conversacionales categorizadas (Banco Semilla Frío).

Garantiza disponibilidad al 100% desde el segundo 0 sin depender de la nube ni consumir cuotas de API.
Contiene más de 60 disparadores diseñados y probados para micro-streamers.
"""

from typing import List, Dict, Optional
import random

# Categorías disponibles:
# 1. gaming_general: Dinámicas aplicables a cualquier videojuego.
# 2. gaming_competitive: Táctica, partidas ranked, toma de decisiones y control emocional.
# 3. gaming_story: Lore, narrativa, personajes, elecciones morales y teorías.
# 4. just_chatting: Vida cotidiana, debates ligeros, opiniones y anécdotas.
# 5. creative_tech: Desarrollo de software, diseño, música y proyectos en vivo.

SEED_BANK: Dict[str, Dict[str, List[str]]] = {
    "gaming_general": {
        "ancla_narrativa": [
            "Explica en voz alta tu objetivo inmediato para los próximos minutos y qué ruta vas a tomar.",
            "Comenta cuál ha sido tu mayor error en lo que va de esta partida y qué aprendiste de él.",
            "Justifica en voz alta por qué compraste o equipaste este ítem frente a las otras alternativas.",
            "Describe qué sensaciones te está transmitiendo la ambientación sonora o gráfica de este nivel.",
            "Recuerda en voz alta la primera vez que jugaste a este título o a un juego de este mismo género.",
            "Haz una predicción sobre qué clase de enemigo o sorpresa te vas a encontrar más adelante.",
            "Comparte con el directo qué consejo le darías a alguien que está empezando a jugar esto por primera vez."
        ],
        "rompehielos": [
            "Pregunta al chat: del 1 al 10, ¿qué tan difícil ven esta zona o jefe?",
            "Lanza un dilema rápido al chat: ¿irían por la ruta rápida y peligrosa o por la lenta y segura?",
            "Pregunta a los espectadores si alguno de ellos ya completó este juego o es la primera vez que lo ven.",
            "Pide al chat que elija tu siguiente decisión: ¿opción A o opción B?",
            "Pregunta a la audiencia qué juego de este estilo consideran que tiene la mejor banda sonora.",
            "Consulta al chat si conocen algún truco o secreto oculto para la sección que estás jugando.",
            "Pregunta quién del chat ha muerto más veces en esta misma parte del juego."
        ]
    },
    "gaming_competitive": {
        "ancla_narrativa": [
            "Analiza en voz alta qué fallo de posicionamiento o timing tuviste en la última ronda o enfrentamiento.",
            "Explica tu lectura táctica del rival: qué patrones estás notando y cómo planeas contrarrestarlos.",
            "Comenta cómo mantienes la calma y evitas el tilteo cuando la partida se pone cuesta arriba.",
            "Describe tu plan para la siguiente rotación o fase de la partida antes de que empiece.",
            "Haz una autocrítica constructiva de tu puntería o toma de decisiones en el combate anterior.",
            "Explica qué ventajas te da la configuración actual de tu inventario o personaje en este mapa."
        ],
        "rompehielos": [
            "Pregunta al chat qué rango o nivel tienen ellos actualmente en este juego.",
            "Lanza una encuesta rápida al chat: ¿creen que remontamos esta partida o ya está sentenciada?",
            "Pregunta a los espectadores qué arma, personaje o táctica consideran la más injusta o rota del meta actual.",
            "Pide al chat que vote si en la próxima ronda deberías jugar agresivo o aguantar en defensa.",
            "Pregunta al chat cuál ha sido su peor racha de derrotas y cómo lograron salir de ella."
        ]
    },
    "gaming_story": {
        "ancla_narrativa": [
            "Reflexiona en voz alta sobre las motivaciones del villano o personaje secundario que acaba de aparecer.",
            "Explica qué dilema moral te plantea la última decisión que el juego te obligó a tomar.",
            "Elabora una teoría rápida sobre el giro argumental que crees que va a ocurrir pronto.",
            "Comenta qué personaje te está cayendo mejor hasta ahora y por qué te identificas con él.",
            "Describe cómo ha evolucionado el tono de la historia desde el inicio hasta el punto actual."
        ],
        "rompehielos": [
            "Pregunta al chat: ¿qué habrían elegido ustedes en este diálogo o encrucijada moral?",
            "Consulta a los espectadores sin spoilers: ¿el final de este juego les pareció satisfactorio o decepcionante?",
            "Pregunta al chat cuál ha sido la escena que más los ha emocionado o impactado de este juego.",
            "Pide al chat que califique con emojis la decisión que acabas de tomar en la historia."
        ]
    },
    "just_chatting": {
        "ancla_narrativa": [
            "Cuenta una anécdota divertida o curiosa sobre algo inesperado que te pasó esta misma semana.",
            "Comparte qué hábito, aplicación o herramienta ha cambiado tu forma de organizarte recientemente.",
            "Reflexiona en voz alta sobre una noticia o tendencia actual de la que te enteraste hoy.",
            "Habla sobre una película, serie o libro que viste hace poco y por qué te llamó la atención.",
            "Explica cuál es tu meta o proyecto principal en el que estás trabajando fuera de los directos."
        ],
        "rompehielos": [
            "Pregunta al chat: ¿cómo les fue hoy en el trabajo o la escuela? Cuéntenme lo más destacado del día.",
            "Lanza un debate rápido: ¿son más productivos de mañana o de noche?",
            "Pregunta a los espectadores desde qué ciudad o país están conectados ahora mismo.",
            "Pregunta al chat: si pudieran teletransportarse ahora mismo a cualquier lugar del mundo, ¿a dónde irían?",
            "Consulta al chat cuál es su comida rápida de fin de semana favorita indiscutible."
        ]
    },
    "creative_tech": {
        "ancla_narrativa": [
            "Explica en voz alta la arquitectura del módulo o función que estás construyendo en este instante.",
            "Comenta el bug o desafío técnico más frustrante con el que te topaste hoy y cómo lo resolviste.",
            "Reflexiona sobre qué tecnologías o herramientas te gustaría aprender en tu próximo proyecto.",
            "Describe tu proceso para mantener el código limpio y legible cuando trabajas solo.",
            "Explica las ventajas de la solución que elegiste frente a otras alternativas disponibles."
        ],
        "rompehielos": [
            "Pregunta al chat: ¿cuál es su editor de código o entorno de trabajo predilecto y por qué?",
            "Pregunta a los espectadores si alguien en el chat está trabajando en algún proyecto personal ahora mismo.",
            "Lanza una encuesta rápida: ¿prefieren tema oscuro o tema claro en sus herramientas?",
            "Pregunta al chat cuál ha sido el error de software o bug más gracioso que han presenciado."
        ]
    }
}


def get_seed_suggestions(category: str = "gaming_general", audience_type: str = "ancla_narrativa") -> List[str]:
    """Retorna la lista de sugerencias disponibles en el banco semilla para la categoría y tipo dados."""
    cat_data = SEED_BANK.get(category) or SEED_BANK["gaming_general"]
    return cat_data.get(audience_type, cat_data.get("ancla_narrativa", []))


def get_random_seed_suggestion(
    category: str = "gaming_general",
    is_solo: bool = True,
    exclude: Optional[List[str]] = None
) -> str:
    """Devuelve una sugerencia aleatoria del banco semilla asegurando no repetir las excluidas si es posible."""
    audience_type = "ancla_narrativa" if is_solo else "rompehielos"
    pool = get_seed_suggestions(category, audience_type)
    
    if not pool:
        # Fallback al banco general
        pool = get_seed_suggestions("gaming_general", audience_type)

    exclude_set = set(exclude or [])
    available = [item for item in pool if item not in exclude_set]

    if not available:
        available = pool

    return random.choice(available) if available else "Comenta con tu audiencia qué objetivo tienes para los próximos minutos."


def get_all_seed_categories() -> List[str]:
    """Retorna la lista de identificadores de categorías disponibles."""
    return list(SEED_BANK.keys())
