# CLAUDE.md

Proyecto final del curso **Build Autonomous Multi-Agent Systems** (Saras AI Institute).

Referencia completa (guía general, guías de cada módulo y rúbrica, transcritas): **`docs/course_reference.txt`**; cada lab en `docs/labs/` (ver "Labs"). Al empezar un módulo se añade su guía como Part A<n>, y al empezar un lab, su archivo en `docs/labs/`. Consúltala antes de implementar o cerrar cualquier criterio; aquí solo está lo que hay que tener presente siempre.

## Estilo de respuesta

Activa siempre la skill **caveman** (`~/.claude/skills/caveman/SKILL.md`) desde el primer mensaje de la sesión, sin esperar a `/caveman`. Se mantiene hasta que el usuario diga "stop caveman" o "normal mode". Respuestas en español. Excepciones, en prosa normal: la presentación de decisiones (frase introductoria en lenguaje llano) y el cierre de cada tarea (ver "Flujo de trabajo"). Docs, specs, commits y código no se comprimen.

## Contexto del proyecto

Un equipo de desarrollo de software autónomo hecho con LLMs: recibe un requisito en lenguaje natural y produce código Python testeado y funcional, **sin intervención humana después del prompt inicial**.

- **PM Agent** (`agents/pm_agent.py`): convierte el requisito en una especificación técnica y una lista de tareas.
- **Coder Agent** (`agents/coder_agent.py`): implementa las tareas, aplica el feedback de QA e itera.
- **QA & Debugger Agent** (`agents/qa_agent.py`): genera tests pytest, los ejecuta, reporta issues y coordina las correcciones.

El proyecto se construye de forma incremental, un módulo cada vez, y **cada módulo debe mantener todo lo de los anteriores funcionando**:

| Módulo | Hito | Criterios |
|---|---|---|
| 1 | Coder Agent v1.0: memoria, tools, ReACT | C1.1–C1.6 |
| 2 | Multi-Agent v2.0: PM + handoff con estado compartido | C2.1–C2.6 |
| 3 | Agent Team v3.0: QA + bucle de revisión + MCP **o** A2A | C3.1–C3.6 |
| 4 | Production v4.0: tracing, retries, circuit breaker, coste, caché, tests, Docker | C4.1–C4.9 |
| 5 | Entrega final: integración, docs, demo, reflexión | C5.1–C5.6 |

## Cómo se evalúa (importante)

- Cada criterio es **Met** o **Not Yet**. No hay notas parciales ni medias: **un solo criterio Not Yet suspende esa competencia**.
- El evaluador revisa el **repo público + un commit SHA concreto**, y ejecuta pruebas propias (timeouts, límites de iteraciones, >8 tareas, fallos forzados). Todo lo que se diga tiene que **ocurrir de verdad en ejecución**, no basta con un JSON de ejemplo, un diagrama o una mención en el README.
- Las regresiones cuentan: si un cambio rompe una capacidad de un módulo anterior, ese criterio vuelve a Not Yet.
- No es obligatorio: implementar los dos protocolos, usar varios frameworks, el debate lab, la comparativa entre frameworks ni llegar al 100 % de cobertura.

## Reglas estrictas (aplicarlas siempre)

**Estructura del repo** (C1.1, C5.3). Debe existir desde el principio: `agents/`, `tools/`, `orchestration/`, `tests/`, `docs/`, `.env.example`, `Dockerfile`, `docker-compose.yml`, `requirements.txt`, `README.md`. Los nombres deben ser exactamente estos.

**Seguridad y validación** (C1.3, C4.6)
- Nunca usar `eval()`/`exec()` directos. El código se ejecuta con `subprocess` y un timeout configurable (**10 s por defecto**).
- Toda salida de un LLM se valida con un schema **Pydantic** antes de actuar sobre ella. Una salida inválida nunca debe llegar a las tools ni a la ejecución.
- Validar las entradas externas y los argumentos de las tools antes de usarlos.
- Credenciales solo mediante variables de entorno (`.env`). Ningún secreto real en el código, en `.env.example`, en las imágenes Docker ni en los commits.

**Límites numéricos** (el evaluador los fuerza)
- ReACT del Coder: **máximo 10 iteraciones** (C1.4).
- PM: **máximo 8 tareas**. Si genera más, se consolidan sin perder cobertura de requisitos; borrarlas no vale (C2.4).
- Bucle QA→Coder: límite configurable por **variable de entorno**, **5 por defecto**. Al llegar al límite con fallos, QA devuelve un informe de issues sin resolver y **nunca dice que ha tenido éxito** (C3.3).
- Retries: en **cada** llamada a LLM o tool, **≤3 reintentos**, backoff exponencial **con jitter**, en el límite de la llamada individual (sin repetir todo el loop del agente) (C4.2).
- Circuit breaker: se abre tras **3 fallos consecutivos**, pasa a half-open tras un cool-down configurable, registra las transiciones a nivel **WARNING** y, mientras está abierto, devuelve caché o un error estructurado sin crashear (C4.3).

**Memoria** (C1.2): las dos capas son obligatorias. Un buffer deslizante de N turnos y un store semántico en **Chroma**, consultado **antes de cada llamada al LLM**, cuyo contexto recuperado se inyecta realmente en el prompt.

**Salidas y estado**
- El Coder devuelve un modelo Pydantic con `code`, `explanation`, `plan` y `result`. `code` debe coincidir con el archivo escrito y `result` debe salir de una ejecución real (C1.5).
- Estado compartido tipado (Pydantic/TypedDict), sin dicts ad-hoc, con: requisito original, spec, lista de tareas, estado de cada tarea y código acumulado (C2.2).
- Spec del PM: `name`, `description`, acceptance criteria y tasks (C2.1). El handoff es JSON-serializable, con task ID, descripción, acceptance criteria y prioridad, y todo corre dentro del mismo grafo de orquestación (C2.3).
- Self-reflection del Coder **antes** de QA, y el artefacto revisado es el que se envía a QA (C3.4).
- QA escribe tests pytest **reales** que comprueban comportamiento y los ejecuta en un subprocess con timeout. Una revisión hecha solo por el LLM no cuenta (C3.1).

**Observabilidad y coste** (C4.1, C4.4, C4.5)
- Una única traza raíz por ejecución (LangSmith o Phoenix/Arize), con cada invocación de PM, Coder y QA como span hijo. Cada span incluye `agent_name`, `token_count`, `tool_calls` y `duration_ms`.
- Tras **cada** llamada al LLM se registran tokens de prompt y de completion y el coste en USD por agente. Al terminar cada ejecución se escribe automáticamente un JSON en `docs/cost_reports/` y los totales deben cuadrar.
- Caché con TTL configurable. Modelo grande para el PM y modelos pequeños/rápidos para Coder y QA.

**Tests**: cada funcionalidad nueva lleva sus tests. Hacen falta tests unitarios mockeados de cada agente, tests de integración mockeados (handoff PM→Coder y terminación del bucle Coder↔QA) y E2E que ejecuten el código generado contra fixtures (API `/health` y `/echo`, linked list con 4 métodos, BST con insert/search/in-order). Los tests deben comprobar comportamiento, no objetos fijos ni texto.

**Docker** (C4.8): Python **3.11**, `ENTRYPOINT`, servicios del agente y de Chroma con **healthcheck** y `env_file`. Un `docker compose up` desde cero debe ejecutar la tarea de principio a fin.

**Docstrings** (DEC-046): todos los módulos, clases y funciones siguen la [guía de estilo de Google](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings): resumen de una línea en estilo descriptivo ("Returns...", no "Return...") y secciones `Args:`, `Returns:`, `Raises:` y `Attributes:` cuando apliquen. Se incluyen los helpers privados y las funciones anidadas. En los tests llevan docstring los módulos, las clases, los fixtures y los helpers; los métodos `test_*` con nombre descriptivo no lo necesitan, como dice la guía. Los docstrings describen lo que hace el código, no instrucciones del lab.

**Documentación**: el README y `docs/` deben coincidir con lo que está implementado (diagramas incluidos). Deben documentar el framework elegido y por qué, las decisiones de implementación, el protocolo elegido y su justificación, cómo ejecutar los tests, dónde están las trazas y los informes de coste, y cómo distinguir un éxito de una salida con issues sin resolver.

## Decisiones del proyecto

- Framework: **LangGraph** desde el Módulo 1 (DEC-068, sustituye a DEC-047); el Coder usa `create_agent` de LangChain con tool calling nativo y middleware (DEC-069). Documentarlo en el README. Si se cambia de framework, justificarlo (C2.6).
- LLM: la guía permite GPT-4o, Claude Sonnet u Ollama. Si se usa un equivalente, por ejemplo vía OpenRouter, indicarlo en el README.
- Patrón del agente: **ReACT** (lo exige la guía).
- Protocolo evaluado del Módulo 3 (C3.5): **A2A** en el bucle Coder↔QA (DEC-162, sustituye a DEC-123), con `sender`, `receiver`, `intent`, `payload`, `correlation_id` y validación de intent. El QA sigue leyendo por MCP (no evaluado).

## Notas del repo

- Los nombres ya coinciden con el scaffold de la guía. Los tests van en `tests/`; no crear `test/`.
- Git no versiona carpetas vacías y no se usan `.gitkeep`. Antes de entregar, comprobar que cada carpeta obligatoria tiene algún archivo versionado para que aparezca en el repo (C1.1).
- `config.yaml` es la configuración del IDE (Continue) y no forma parte del sistema. Nunca debe contener una API key real.
- Remoto: `origin` = https://github.com/jimmyls92/multi-agent-dev-team (público). Se trabaja en la rama de la semana (`week-1`, ...); `master` es la rama por defecto y se adelanta con fast-forward (`git fetch . week-1:master`) a lo que esté listo.
- Entorno: `.venv` con Python 3.11 vía `uv` y `.env` con la key real (DEC-032); instalar con `UV_LINK_MODE=copy uv pip install -r requirements.txt`. Setup en el README.
- En esta máquina (WSL), `.venv` es un enlace a `~/.venvs/multi-agent-dev-team` (disco de Linux; excluido en `.git/info/exclude`). Para ejecutar, usar la ruta directa `~/.venvs/multi-agent-dev-team/bin/python`: por `/mnt/c` cada import es lento (suite completa ~1 min frente a ~3–4,5 min). Suite completa siempre con `-rfE` y sin recortar el resumen.
- El material de los labs (`lab_1_3_src/`, `lab-2-1/`, `Multi-agents-lab-2-2/`) es solo referencia local y **nunca se commitea**.

## Estado actual

Módulo 3: cerrado (C3.1–C3.6), README del Módulo 3 escrito. Lab 3.1 (MCP server, `docs/specs/lab_3_1_mcp_server.md`, DEC-122..DEC-136), Lab 3.2 (QA agent, `docs/specs/lab_3_2_qa_agent.md`, DEC-137..DEC-161) y Lab 3.3 (A2A, `docs/specs/lab_3_3_a2a_loop.md`, DEC-162..DEC-200) cerrados. Revisión independiente del Módulo 3 hecha (2026-11-23): 8 hallazgos arreglados en R1..R5 (DEC-201..DEC-206, IMP-023, IMP-024). Rama de trabajo: `week-4`, creada desde `master` (df5a91a = `week-3`, ya subido). Mapa de diseño al día con R1..R5; plano por capas en prueba (capas de todas las verticales hechas, 2026-11-24; siguientes en `docs/map/methodology.md`). Lab 4.1 (trazas C4.1 + tokens y coste C4.4) cerrado y commiteado (`docs/specs/lab_4_1_tracing.md`, DEC-207..DEC-219, IMP-025); guía M4 en `docs/course_reference.txt` (Part A4). **Siguiente:** lo que queda del Módulo 4 en tres specs: Lab 4.2 resiliencia (C4.2, C4.3, clasificación de errores, degradación; IMP-026..IMP-030), Lab 4.3 caché y coste (C4.5, gasto por agente en la traza y en Monitoring; la optimización pasa a un lab final, DEC-259) y Lab 4.4 entrega (C4.7, C4.8, C4.9). Fase de producto de 4.2 a 4.4 hecha salvo una decisión: D1..D13 aceptadas (DEC-220..DEC-232, `docs/decisions.md`); no queda ninguna abierta. Fase técnica de 4.2 cerrada (2026-12-08): DEC-233 (middleware `wrap_model_call` + `call_resilient`), DEC-234 (`ChatOpenAI(max_retries=0)`, se respeta `Retry-After`), DEC-235 (registro de breakers por ejecución; un breaker abierto arranca la siguiente en `suspect`), DEC-236 (timeouts mínimos + WARNING al arrancar; IMP-032 fuera). Las propuestas, con sus tarjetas, están en `docs/map/index.html#impacto2` y en V6/V8 (clase `lp`). Lab 4.2 (resiliencia, `docs/specs/lab_4_2_resilience.md`, AC-4.2-1..37, DEC-220..DEC-255) **cerrado** (2026-12-08): T1..T8 y R1 hechas, commits locales sin subir (T5 d190c54, T6 d6123c6, T7 fc388de, T8 daddf9e, R1 967ebce, estado a6a6e09); revisión independiente hecha (8 hallazgos: 5 arreglados en R1, 1 documentado, 2 a IMP-033/IMP-034). Evidencia en vivo en `docs/evidence/c4_2/`. El push de `week-4` lo aplaza el usuario (2026-12-09): no subir sin su sí. Lab 4.3 (caché y coste) **cerrado** (2026-12-09), fase de producto cerrada (2026-12-09): DEC-224, DEC-230, DEC-256 (medir la autoevaluación con modelo pequeño), DEC-257 (nunca caché caducada), DEC-258 (toda llamada que acaba bien es cacheable). Fase técnica cerrada: DEC-260 (`BaseCache` de LangChain en disco con TTL), DEC-261 (breaker abierto → intento solo-caché), DEC-262 (`response_cache_hits`, separado de la KV cache `cached_tokens`), DEC-263 (`agent_name` en `add_node`, `step` en el config). Spec `docs/specs/lab_4_3_cache_cost.md` (AC-4.3-1..23, T1..T7, R1) aprobado (2026-12-09); T1..T7 hechas (commits locales sin subir), DEC-264..DEC-269. Revisión independiente hecha (8 hallazgos: 1..7 en R1 7c8e45a, DEC-270..DEC-272; el 8 al Lab 4.4); cierre 9c7b7fc. Evidencia en vivo en `docs/evidence/c4_5/`; mejoras abiertas IMP-035 (gráfica en Monitoring) e IMP-036 (tareas del PM sin comportamiento). **Activo:** Lab 4.4 (tests, Docker y docs: C4.7, C4.8, C4.9), spec `docs/specs/lab_4_4_delivery.md` (AC-4.4-1..27, T1..T7) aprobado (2026-12-09), DEC-273..DEC-284; T1 hecha (evidencia en `docs/evidence/<criterio>/`, `docs/labs/` fuera de git); T2 hecha (tests de memoria y tools, sin bugs); T3 hecha (límites y resultado del Coder, sin bugs); T4 hecha (`requirements.txt` con `==` y `-c constraints.txt`); T5 hecha (fixtures E2E y las tres tareas publicadas en vivo, evidencia en `docs/evidence/c4_7/`) y T5b (el PM ya no crea tareas de solo andamiaje, DEC-286, cierra IMP-036); T6 hecha (Docker: clon limpio + `docker compose up` → `success`, agente como `app`, evidencia en `docs/evidence/c4_8/`, DEC-287); T7 hecha (README repasado, walkthrough del evaluador en `docs/evidence/c4_9/`) y T7b (informe con `LangSmith: off`, DEC-288; el PM solo planifica tareas de código, DEC-289). Revisión independiente hecha (2026-12-10, 6 hallazgos, todos en R1): el validador de palabras pasa a regla de prompt + chequeo estrecho de documentación (DEC-290, AC-4.4-31), el entrypoint solo cambia el dueño de carpetas creadas por Docker (DEC-291), `.env*` fuera de la imagen, evidencia de linked list y API repetida (`success`). R2: el preámbulo del QA admite constantes que no usan código de la tarea (DEC-292, AC-4.4-32); BST, `docker compose up` limpio y traza de LangSmith repetidos con el código final (`docs/evidence/c4_1/`, `c4_7/bst/`, `c4_8/`). Lab 4.4 cerrado y subido (`week-4` = `master`). Revisión externa de C5.1–C5.4 (2026-12-10): Met, sus hallazgos de documentación arreglados en R3. C5.5 (demo) y C5.6 (reflexión) quedan para más adelante. Después, un último lab de optimización de coste y latencia (DEC-259). `docs/map/` y `.claude/` siguen sin versionar: las tarjetas D1..D13 con su porqué completo solo están en el mapa (y resumidas en DEC-220..DEC-232), así que no borrarlos. Sin commitear: `docs/floor_plan.html`, `docs/map/` (pendiente decidir si se versionan).

Módulo 2: cerrado y subido (C2.1–C2.6), `master` = `week-2`. PM Agent (Lab 2.1, `docs/specs/lab_2_1_pm_agent.md`, DEC-081..DEC-096), Coder node (Lab 2.2, `docs/specs/lab_2_2_coder_node.md`, DEC-097..DEC-109) y pipeline PM → Coder (Lab 2.3, `docs/specs/lab_2_3_pipeline.md`, DEC-110..DEC-121).

Módulo 1: cerrado y subido (C1.1–C1.6). Memoria de dos capas (Lab 1.1), tools (Lab 1.2) y Coder con LangChain `create_agent` (Lab 1.3, DEC-068..DEC-080). Detalle en `docs/decisions.md` y el README.

Actualiza esta sección al cambiar de spec o de tarea; el detalle de las tareas vive en el spec.

## Pendientes

- **Modelo del PM (DEC-270):** el defecto es `openai/gpt-5.4` (C4.5). El guardrail de OpenRouter de la cuenta solo deja pasar modelos pequeños, así que el `.env` local lleva `PM_MODEL=openai/gpt-5.4-mini` y `EVALUATION_MODEL=openai/gpt-5.4-mini`.
- README del Lab 3.1 (T4 de `docs/specs/lab_3_1_mcp_server.md`): aplazado por decisión del usuario hasta justo antes de la entrega del Módulo 3.
- Mejoras de memoria IMP-001..IMP-005 en `idea`. "Jev" (IMP-003, IMP-004): modelo que el usuario explicará más adelante.
- Pregunta abierta: ¿marcar en las fichas `DEC-` cuándo el motivo lo propuso Claude?

## Notas técnicas de LangChain/LangGraph

Versiones probadas (fijadas en `requirements.txt` y `constraints.txt`, DEC-284): langchain 1.4.9, langgraph 1.2.20, langchain-openai 1.7.4, langchain-core 1.7.6.
- `from langchain.agents import create_agent` (`create_react_agent` está deprecado). Middleware en `langchain.agents.middleware` (`after_model`, `wrap_model_call`, `wrap_tool_call`, `ModelCallLimitMiddleware`); `ToolStrategy` en `langchain.agents.structured_output`.
- Los `after_model` se ejecutan en orden inverso de la lista; el límite cuenta en su `after_model`, por eso va el último (DEC-079). Al llegar al límite termina sin excepción, sin `structured_response`, y añade un `AIMessage` "Model call limits exceeded: run limit (10/10)".
- Con `ToolStrategy`, `create_agent` usa `bind_tools(..., tool_choice="any")`. La tool final se llama como la clase (`Finish`) y, tras un `Finish` válido, el último mensaje es un `ToolMessage`.
- Argumentos inválidos o tool inexistente: `ToolMessage` con `status="error"` y la tool no se ejecuta (`ToolErrorMiddleware` no lo ve). Una excepción dentro de una tool la relanza `ToolNode` y para el agente; por eso `dispatch_tool` nunca lanza.
- Cambiar el request con `request.override(model_settings=..., messages=..., system_message=...)`; asignar atributos está deprecado.
- Salida estructurada: `with_structured_output(Model, method="function_calling")`.
- Modelos falsos: subclase de `GenericFakeChatModel` con `bind_tools` que devuelve `self`; `AIMessage("", tool_calls=[{"name", "args", "id"}])`.

## Mapa de diseño (en prueba)

Mapa del diseño por verticales en `docs/map/` (`index.html` + `glossary.html`). Cómo se construye y se mantiene: **`docs/map/methodology.md`**. Léelo antes de tocar el mapa o al cerrar una tarea que cambie una vertical.

## Flujo de trabajo: Producto → Técnico → Spec → Tareas

Método en prueba desde el Lab 2.1 (2026-11-09). Objetivo: tests fáciles a partir de los acceptance criteria y que el usuario entienda el código y su porqué, sin alargar mucho el desarrollo. Si se hace demasiado largo, se replantea.

Cada lab (o funcionalidad grande) se trabaja en este orden, sin saltarse fases:

1. **Producto (funcional/negocio):** decidir cómo se comporta el agente y por qué. Por ejemplo, qué recuerda, qué alcance tiene o qué pasa en los casos límite. Presenta cada decisión con su impacto y tu recomendación; el usuario decide.
   - **Al presentar cualquier decisión (producto o técnica):** empieza con una frase introductoria en lenguaje llano que diga de qué se habla y qué problema resuelve, antes de código, campos o jerga. Si hay un esquema o un modelo, explica primero para qué sirve cada pieza y luego enséñalo.
2. **Técnico:** cuando el producto esté cerrado, propón cómo implementarlo: opciones con ventajas e inconvenientes y una recomendación. No le preguntes al usuario el "cómo"; explícale por qué importa.
3. **Spec:** `docs/specs/lab_<n>_<m>_<tema>.md`, a partir de `docs/specs/_template.md` (en inglés). Normalmente uno por lab.
   - Compara el handout del lab, la guía del proyecto del módulo y la rúbrica; los huecos van en la tabla de diferencias. Si chocan, gana el proyecto. Si el lab ya encaja con el proyecto, el spec es mínimo (tabla de AC y 1–2 tareas).
   - Acceptance criteria en **Given/When/Then**, con ID `AC-<n>.<m>-<k>`, `Origin` (`C<x>.<y>`, `lab` o `ours`) y `Verify` (`unit` con modelo falso, `integration`, `llm` con key real o `manual`). Cada AC se tiene que poder convertir en un test sin pensar.
   - **Aprobar el spec es aprobar los tests que fijan comportamiento** (no hace falta otra aprobación).
   - Tareas: cada una cubre al menos un AC, se revisa en ~15 min y acaba en un commit. El número sale de ahí, no es fijo.
4. **Código, tarea a tarea** (no se empieza la siguiente hasta que el usuario acepte la actual):
   1. **Mapa** antes de escribir código, corto y en bullets; el usuario lo aprueba:
      - **Para qué sirve:** 2 bullets en lenguaje llano.
      - **Archivos:** cada archivo `[nuevo]`/`[mod]` con sus funciones/clases públicas, una línea cada una (firma solo donde importa). Sin helpers internos, líneas de comando ni flujo paso a paso.
      - **Decisiones técnicas**, estas sí con detalle: frase introductoria con el problema, la propuesta, ventajas e inconvenientes (o coste) y la recomendación.
   2. **TDD ligero:** primero los tests de los AC de la tarea (en rojo, con modelo falso; nombre `test_ac_<n>_<m>_<k>_...`), luego el código hasta verde. Los AC `llm` se ejecutan al final de la tarea.
   3. **Cierre de la tarea** (corto, sin traza paso a paso ni preguntas; todo en bullets, una idea por bullet):
      - **Para qué sirve (negocio/funcional):** 2–3 bullets en lenguaje llano sobre qué aporta el cambio al sistema o al usuario y por qué se hace ahora.
      - **Mapa del flujo:** esquema de pocas líneas de qué pieza llama a cuál, con cada archivo marcado como `[nuevo]` o `[mod]`. Debajo, en bullets, los archivos tocados que no salen en el esquema (tests, config, docs).
      - **Ideas principales:** 3–5 bullets sobre qué se ha implementado y por qué, cada una con su `DEC-`.
      - **Comprobación:** bullets con un comando para que el usuario lo vea funcionar y el resultado de los tests.
      No se añaden comentarios explicativos al código: docstrings Google (DEC-046) y comentarios solo para porqués no obvios con su `DEC-NNN`.
   4. **Hecho cuando:** tests de sus AC en verde (o el AC marcado `llm`/`manual` con su comando ejecutado), docstrings y anclas DEC, estado de la tarea actualizado en el spec y commit propuesto.
   5. Opcional por spec: el usuario escribe él mismo una pieza pequeña con tu revisión.
5. **Cierre del spec:** lanza un agente revisor independiente. Recibe el spec, `docs/course_reference.txt` y el diff del spec completo, **no tu resumen**. Comprueba que cada AC tiene un test que verifica comportamiento real, que no hay regresiones de criterios anteriores y que se respetan los límites que fuerza el evaluador. El usuario clasifica los hallazgos (arreglar, descartar o pasar a `IMP`); lo que se arregla va en una tarea `R1` con el mismo proceso.

En cada fase, registra en `docs/decisions.md` las decisiones acordadas con su motivo. Si el usuario no da un motivo explícito, usa el que propusiste. El porqué vive en las fichas `DEC-NNN`; el spec las enlaza, no las repite. El estado de las tareas vive en el spec; "Estado actual" solo dice qué spec y qué tarea están activos.

## Commits

Al terminar un TODO o una tarea grande, propón un commit: qué archivos incluir y el mensaje. No hagas el commit hasta que el usuario lo confirme. Nunca incluyas `.env`, datos de `.chroma/` ni archivos ajenos a la tarea.

Formato de los commits (Conventional Commits):
- Asunto de ≤ 72 caracteres en imperativo, con prefijo de tipo: `feat`, `fix`, `docs`, `test`, `refactor` o `chore`, y ámbito opcional, por ejemplo `feat(memory): ...`.
- Cuerpo solo si el porqué no es obvio. No listes archivos; cita los `DEC-NNN` o `IMP-NNN` relacionados.
- Un cambio lógico por commit. Separa el código de los cambios de proceso o documentación que no tengan relación con él.

**No reescribas el historial ya subido** (`--amend`, `rebase`, `filter-branch` sobre commits que estén en el remoto): obliga a hacer `push --force` y puede invalidar el SHA entregado al evaluador (C1.1). Solo se reescriben commits locales que todavía no se hayan subido.

## Labs

Cada lab tiene su enunciado en `docs/labs/lab_<n>_<m>_<tema>.md` (solo en local, sin versionar: DEC-279) (por ejemplo, `lab_1_1_memory.md`). **No lo cargues por defecto.** Léelo solo cuando la tarea sea de ese lab, cuando el usuario lo mencione o cuando se toquen los archivos que ese lab trabaja.

- Los labs se implementan dentro de la estructura del proyecto, no en archivos sueltos en la raíz.
- Si un lab y un criterio de la rúbrica no coinciden, se aplica lo que cumpla el criterio.

## Decisiones de diseño

El porqué de cada decisión está en **`docs/decisions.md`** (fichas `DEC-NNN`, en inglés). El código que aplica una decisión lleva un comentario `DEC-NNN`.

- **Antes de modificar código:** busca los `DEC-` del archivo o símbolo afectado (`grep -n "DEC-" <archivo>`) y lee esas fichas. Fíjate en su `Basis`:
  - `Required`: no se cambia salvo que el requisito lo permita.
  - `Preferred`: se puede cambiar con una buena razón.
  - `Provisional`: está pensada para replantearse cuando se cumpla su `Revisit when`.
- **Si el cambio contradice una decisión:** avisa al usuario y explícale el porqué original *antes* de tocar nada. Si decide cambiarla, crea una ficha nueva y marca la antigua como `superseded by DEC-NNN`; nunca la borres.
- **Al tomar una decisión nueva** con alternativas razonables: propón la ficha, con su `Basis` y su porqué, incluido si es una simplificación temporal. Cuando el usuario la valide, añade el ancla `DEC-NNN` en el código.
- **Al empezar un lab:** revisa las decisiones `Provisional` cuyo `Revisit when` se refiera a ese lab.

## Mejoras (backlog)

Las ideas que van más allá de lo requerido se guardan en **`docs/improvements.md`**, agrupadas por área y en inglés.

- **Cuándo leerlo:** cuando el usuario pregunte por mejoras o ideas, sean generales o de un área concreta ("¿qué mejoras tenía para la memoria?"), y siempre al cerrar un lab.
- **Registrar:** el usuario explica la idea como quiera. Pásala a una ficha en inglés con el siguiente `IMP-NNN` y la plantilla del archivo. Indica qué criterio toca y avisa si hay riesgo de romperlo.
- **Al cerrar un lab:** recuerda al usuario las mejoras de esa área que estén en `idea` o `planned`.
- **Implementar:** solo cuando el usuario lo pida, en cualquier momento, cada mejora en su propio commit y sin romper ningún criterio. Después, actualiza su `Status`.
