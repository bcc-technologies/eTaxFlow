# eTaxFlow — Arquitectura Modular

Este documento describe los límites de módulos, el grafo acíclico de dependencias entre apps y las capas de servicio del repositorio.

## Grafo de dependencias en runtime (DAG estricto — 0 ciclos)

```mermaid
flowchart TB
    L0A["audit\n(AuditEvent + record_audit_event)"]
    L0B["organizations\n(Organization)"]

    L1A["contacts\n(Contact + natural_keys + merge)"]
    L1B["documents\n(Document + store_generated_invoice_document)"]
    L1C["invoicing\n(Invoice, InvoiceLine, ProductService + invoicing.services)"]

    L2["fiscal\n(Catálogos DGII + InternalDocumentCode + ENCFSequenceRange)"]

    L3["ecf\n(ECFDocument, mapeo DGII, XML/PDF, XSD, contratos, /fe/* stubs, admin_actions)"]

    L4["core\n(healthz, readyz, seed_bcc, demo cleanup)"]

    L1A --> L0A
    L1B --> L0A
    L1C --> L0A
    L2 --> L0A
    L2 -. "CLI allocate_demo_encf" .-> L1C
    L3 --> L0A
    L3 --> L0B
    L3 --> L1A
    L3 --> L1B
    L3 --> L1C
    L3 --> L2
    L4 --> L0B
    L4 --> L1A
    L4 --> L1C
    L4 --> L2
    L4 --> L3
```

Este invariante (grafo acíclico en runtime) se verifica automáticamente en cada corrida de CI mediante `ModularityAndDependencyBoundaryTests.test_runtime_app_dependency_graph_is_acyclic`.

## Capa de servicios compartidos

| Módulo | Responsabilidad | Beneficio |
| :--- | :--- | :--- |
| `audit/services.py` | `record_audit_event(...)` | Punto único para auditoría inmutable (facilita logging estructurado o hash-chaining futuro). |
| `documents/services.py` | `store_generated_invoice_document(...)` | Persistencia transaccional con `select_for_update()`, deduplicación SHA-256 y versionado atómico compartida por los 4 generadores XML/PDF. |
| `invoicing/services.py` | `recalculate_invoice_totals`, `transition_invoice_status`, `validate_issued_invoice_immutability` | Separa la máquina de estados y agregación SQL de los modelos ORM. |
| `ecf/admin_actions.py` | Acciones e-CF / e-NCF para `InvoiceAdmin` | Desacopla `invoicing/admin.py` de `ecf` y `fiscal.services` mediante `InvoiceAdmin.register_extension_actions(...)`. |
| `ecf/lab_admin.py` | Admins de solo lectura para tablas `InboundXMLLab*` | Oculto automáticamente en staging/producción (`ETAXFLOW_ENABLE_LAB_ADMIN=false` cuando `DEBUG=false`). |
| `ecf/dgii/labs/` | 24 módulos de laboratorios offline de pre-certificación | Aislados fuera del núcleo `ecf/dgii/` con frontera unidireccional (`labs → core`, nunca `core → labs`). |
| `ecf/signing/` | Motor XMLDSig RSA-SHA256 (`PKCS12FileSignerBackend`, `PEMFileSignerBackend`, `EphemeralTestSignerBackend`, `DisabledSignerBackend`) | Firma y verificación criptográfica en proceso (`lxml` + `cryptography`), fail-closed por defecto (`SIGNING_ENABLED=false`). |
| `ecf/dgii/services/http_transport.py` | Cliente HTTP DGII (`HttpDGIITransport`) | Flujo Semilla → firma XMLDSig → Token cacheado en Django cache → Recepción / Consulta `TrackId` / ACECF; fail-closed (`DGII_LIVE_TRANSPORT_ENABLED=false`). |
| `ecf/dgii/xml_messages/` | Builders XML `Tipo 31`, `Tipo 32`, `RFCE`, `Tipo 33`, `Tipo 34`, `ANECF`, `ARECF` y `ACECF` | Generación determinista v1.0 lista para firma XMLDSig sin etiquetas vacías ni dependencia de archivos XSD externos. |
| `ecf/printed/dgii_qr.py` y `ri_pdf.py` | URLs `ConsultaTimbre` / `ConsultaTimbreFC` y Representación Impresa (RI) PDF con QR vectorial | Renderiza QR ISO 18004 puro en vectores PDF (`segno`) sin dependencias pesadas de imagen. |
| `ecf/dgii/security.py` y `inbound_auth.py` | Controles inbound `/fe/*`, autenticación `semilla` → `validacioncertificado` (anti-replay) y respuesta `ARECF` firmada | Dual-key fail-closed (`503` por defecto); al habilitarse exige rate limit (`429`), Content-Type (`415`), body cap (`413`), Bearer token opcional (`401`), verificación XMLDSig (`422`) y retorna `<ARECF>` firmado con XMLDSig. |
| `ecf/services/emission_pipeline.py` | Pipeline controlado end-to-end (`prepare_and_enqueue_ecf_emission` + CLI `emit_ecf_pipeline`) | Valida factura → genera XML (Tipo 31/32/33/34 + RFCE < RD\$250k) → firma XMLDSig (fail-closed) → guarda XML + RI PDF con QR en bóveda `Document` y `ECFDocument` → encola `SUBMIT_ECF`. |
| `ecf/services/submission_queue.py` | Cola asíncrona y contingencia sobre PostgreSQL (`DGIISubmissionJob`) | `select_for_update(skip_locked=True)`, reintentos con backoff exponencial, `CONTINGENCY_HOLD`, auto-encolado de `POLL_STATUS` y CLI `process_dgii_queue`. |
| `etaxflow/config/` | Builders de `env`, `database`, `storage` y `dgii` | Mantiene `etaxflow/settings.py` compacto (~120 LOC) y fácil de auditar/testear. |

## Siguiente paso de modularización (cuando se apruebe fase DGII live)

1. Evaluar si las 3 tablas `InboundXMLLab*` deben permanecer en `ecf` o migrar a una app opcional `ecf_labs` excluible de `INSTALLED_APPS` en producción.
2. Preparar una app dedicada `dgii_transport` + worker asíncrono (cola sobre PostgreSQL o Redis) cuando se apruebe la certificación oficial y la firma XMLDSig real.
3. Archivar o retirar `legacy_prototype/` y `factura_0001.json` una vez confirmado con el desarrollador.
