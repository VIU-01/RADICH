# M19.2 — Primer nodo LLM OpenAI (propuesta experimental)

**Estado:** rama de desarrollo; NO fusionada, NO desplegada, sin llamadas reales ni costes confirmados.

## Objetivo y aislamiento

El primer proveedor será OpenAI mediante la **Responses API** y el SDK Python opcional.
Un contrato `LLMAdapter.generate(text)` separa el DAG del proveedor; la primera
implementación es `OpenAIResponsesAdapter`. No se sustituyen M15, la aplicación
A01 simulada, sus contenedores, contraseñas o bases de datos actuales.

DAG experimental: `extract -> agent_a01_llm`. El segundo nodo está protegido
por permiso **llm.openai.generate** de M11, concedido exclusivamente por el servidor.
A01 simulado conserva `extract -> agent_a01` sin ninguna llamada de red.

## Comportamiento implementado en esta rama

- Una llamada no-streaming a `client.responses.create` con `store=False`,
  `tools=[]`, instrucciones fijas y modelo seleccionado por el servidor.
- Rechazo de entrada vacía o de más de 10.000 caracteres.
- Límite de salida de 256 tokens por defecto, tiempo de espera 20 s y 0 reintentos
  en el SDK. Son límites de petición, **no un presupuesto monetario**.
- Token usage (entrada/salida) y respuesta del modelo forman parte del resultado
  del nodo, sujeto a la persistencia habitual del Core; no se registran secretos.
- Errores del proveedor tratados sin revelar cuerpos de respuesta o claves.
- Factoría opt-in `radich.agents.llm_testing_deployment:build_app`, desactivada
  salvo `RADICH_M19_LLM_TESTING_ENABLED=yes`. Las credenciales específicas
  `RADICH_M19_*` **no** recurren a las variables existentes de M15/A01.
- Instalación futura del complemento: `pip install '.[llm,api,postgres]'`.
  No se ha cambiado el Dockerfile ni el Compose vigente.

## Condiciones antes de cualquier prueba con la API real

1. Crear un servicio y base PostgreSQL **separados**, sin compartir el DSN ni
   contraseñas de M15/A01; especificar expresamente la configuración de red.
2. Elegir modelo OpenAI disponible y con facturación habilitada, validar tarifa
   y límites de gasto en el proyecto de OpenAI. Usar solo texto sintético.
3. Configurar, exclusivamente en el servidor, `RADICH_M19_DATABASE_URL`,
   `RADICH_M19_API_KEY`, `RADICH_M19_OPENAI_API_KEY` y
   `RADICH_M19_OPENAI_MODEL`, además de la bandera de testing. Nunca
   subir claves, .env, dumps, respuestas sensibles ni datos reales a Drive/Git.
4. Ejecutar CI primero; después revisión y autorización expresa de merge.
   **No desplegar automáticamente** ni tocar M15. Despliegue posterior por
   PuTTY, con pruebas de aislamiento y salud antes de darlo por aceptado.

## Límites y riesgos conocidos

- Las pruebas automatizadas usan clientes falsos; no confirman conectividad,
  facturación, calidad del modelo o salida de red desde el VPS.
- `store=False` evita almacenar la respuesta como objeto persistente de la
  API, pero no equivale a una garantía global de cero retención de datos.
- RADICH sí guarda entradas y salidas/checkpoints en su propia PostgreSQL.
- Un crash tras recibir la respuesta pero antes de persistir checkpoint puede
  ocasionar una **segunda llamada facturable** al reanudar; no se garantiza
  exactly-once para efectos externos.
- La medida de tokens no equivale a coste exacto; tarifas y tokens de
  razonamiento/otros conceptos requieren conciliación con el proveedor.
- No hay UI, HTTPS público, herramientas externas ni autonomía; sigue siendo
  sandbox y requiere aprobación de pruebas reales.

## Pruebas de aceptación antes de fusionar

- Tests unitarios: llamada Responses acotada y sin tools; sin permiso no se llama
  al adaptador; configuración fail-closed; errores sanitizados y uso de tokens.
- CI de GitHub completa, revisión del diff, ninguna regresión sobre M15/A01.
- Una prueba de red real se planificará **después**, con claves privadas,
  presupuesto acotado y despliegue específico aprobado.

Referencias: https://platform.openai.com/docs/api-reference/responses ,
https://platform.openai.com/docs/quickstart ,
https://github.com/VIU-01/RADICH .
