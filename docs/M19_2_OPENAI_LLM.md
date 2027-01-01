# M19.2 — Primer LLM OpenAI y control de costes (experimental)

**Estado 01/01/2027:** PR #21 en rama, NO fusionada, NO instalada en VPS; 0 llamadas facturables realizadas en este desarrollo. Los controles de precio están implementados en la rama, pendientes de integración y revisión CI.

## Alcance técnico

- DAG aislado: `extract -> agent_a01_llm`, protegido por permiso servidor `llm.openai.generate` y política M11.
- Adaptador neutral `LLMAdapter.generate(text)` y primera implementación `OpenAIResponsesAdapter` mediante Responses API. SDK opcional `openai>=3,<4`.
- Una llamada sin streaming: `store=False`, `tools=[]`, instrucciones fijas, modelo solo del servidor, máximo 256 tokens de salida, timeout 20 segundos y 0 reintentos SDK. Texto máximo 10.000 caracteres.
- A01 simulado y M15 conservan sus rutas, bases, contenedores y comportamiento. La fábrica `radich.agents.llm_testing_deployment:build_app` solo se habilita con `RADICH_M19_LLM_TESTING_ENABLED=yes`.
- La base PostgreSQL M19 debe ser distinta de las bases de M15 y A01. No hay Compose M19 ni despliegue autorizado.

## Control económico implementado (USD)

`src/radich/integrations/costs.py` incorpora:

1. **Tarifas explícitas** `TokenRates`: USD por un millón de tokens de entrada/salida. Debe configurarse una tarifa verificada del modelo elegido; no hay precios inventados ni una lista automática de proveedores.
2. **Límites** `BudgetCaps`: máximo por `run_id` y presupuesto agregado por mes UTC. Cada solicitud reserva previamente el importe estimado con una transacción PostgreSQL y bloqueo de fila mensual (protege frente a solicitudes concurrentes).
3. **Bloqueo previo** `CostGuard`: el permiso LLM ya no permite llamar sin un guard de costes; si la reserva falla, no se hace la llamada. Cada `run_id` solo puede reservar una vez, incluso tras caída/reinicio.
4. **Liquidación**: se registra consumo de tokens entregado por OpenAI y coste estimado en USD con `Decimal`. Se conservan datos en las tablas `radich_llm_months` y `radich_llm_calls` del PostgreSQL M19. Las reservas consumen el saldo mensual hasta liquidarse o reconciliarse manualmente.
5. **Incertidumbre**: ante error de proveedor, uso de tokens incompleto, fallo de contabilidad o caída de proceso se retiene la reserva (estado `UNCERTAIN` o `RESERVED`). Se prohíbe reejecutar automáticamente ese mismo `run_id`; la verificación y conciliación son operaciones manuales locales.
6. **Consulta de consumo**: endpoints exclusivos del servicio opt-in M19, autenticados con `X-API-Key`:
   - `GET /v1/costs/budget`: mes UTC, moneda USD, máximo, gastado, retenido, disponible, alerta `OK / NEAR_LIMIT / BLOCKED`.
   - `GET /v1/runs/{run_id}/cost`: modelo, estado `RESERVED / UNCERTAIN / SETTLED / RECONCILED`, tokens y cargo estimado. No exponen secretos, entradas ni respuestas del modelo.

## Configuración privada obligatoria para M19

Variables independientes y exclusivas del servicio experimental:

```text
RADICH_M19_LLM_TESTING_ENABLED=yes
RADICH_M19_DATABASE_URL=<DSN privado de PostgreSQL M19>
RADICH_M19_API_KEY=<clave privada distinta de M15/A01>
RADICH_M19_OPENAI_API_KEY=<clave del proyecto OpenAI>
RADICH_M19_OPENAI_MODEL=<modelo verificado>
RADICH_M19_INPUT_USD_PER_1M=<tarifa USD entrada por 1M>
RADICH_M19_OUTPUT_USD_PER_1M=<tarifa USD salida por 1M>
RADICH_M19_MAX_RUN_USD=<presupuesto USD por ejecución>
RADICH_M19_MAX_MONTH_USD=<presupuesto USD mensual>
```

No incluir claves reales en GitHub, Drive o chat. No habilitar la bandera sin base separada, tarifas reales verificadas, límites aprobados y pruebas satisfactorias. Si el presupuesto mensual ya contiene registros, cambiar su máximo desde configuración provoca un bloqueo seguro de nuevas reservas; exige conciliación operativa.

## Limitaciones importantes

- **No constituye una barrera absoluta a toda la facturación de OpenAI.** El precontrol reserva un límite local conservador a partir de bytes UTF-8, instrucciones y máximos de salida; los tokens realmente facturados, precios actualizados, recargos, otros servicios y diferencias contables pueden generar desviaciones. Incluso un cargo real superior a la reserva se registra y bloquea solicitudes posteriores. Aplicar además los límites/alertas disponibles del proveedor y auditar la factura.
- Las entradas en caché se contabilizan conservadoramente a tarifa estándar. No hay conversión automática a euros, impuestos ni cálculo de costes por herramientas/modelos multimodales.
- Un proceso que cae después de liquidar el coste pero antes del checkpoint no debe relanzar el proveedor: queda bloqueado para revisión manual; no se promete `exactly-once` ni recuperación autónoma de ese caso.
- El código y las pruebas automáticas de la PR utilizan clientes ficticios, **no** verifican conexión, facturación, salida de red ni calidad de OpenAI. Solo hay pruebas del sandbox M19.1 anterior.
- `store=False` no supone garantía de cero retención del proveedor; RADICH sí conserva entradas/salidas propias en PostgreSQL. Evitar datos personales o confidenciales en el sandbox.

## Criterios de aceptación para la PR

- Pruebas unitarias sin red: cálculos decimales, límites, denegación sin guard, bloqueo previo a la llamada, registro de tokens, error incierto y ausencia de reintentos automáticos.
- Pruebas PostgreSQL reales en CI (base de pruebas): límites concurrentes por mes, bloqueo ante duplicados, liquidación, reserva retenida y reconciliación manual.
- Comprobación de endpoints de costes autenticados, ausentes en M15/A01.
- CI verde, revisión del diff y autorización explícita para fusionar. Posterior servicio M19 en un Compose nuevo independiente, instalado por PuTTY y con aprobación adicional de cualquier llamada real/facturable.

**Referencias:** https://github.com/VIU-01/RADICH/pull/21 · https://platform.openai.com/docs/api-reference/responses · https://platform.openai.com/docs/quickstart
