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
| `etaxflow/config/` | Builders de `env`, `database`, `storage` y `dgii` | Mantiene `etaxflow/settings.py` compacto (~120 LOC) y fácil de auditar/testear. |

## Siguiente paso de modularización (cuando se apruebe fase DGII live)

1. Evaluar si las 3 tablas `InboundXMLLab*` deben permanecer en `ecf` o migrar a una app opcional `ecf_labs` excluible de `INSTALLED_APPS` en producción.
2. Preparar una app dedicada `dgii_transport` + worker asíncrono (cola sobre PostgreSQL o Redis) cuando se apruebe la certificación oficial y la firma XMLDSig real.
3. Archivar o retirar `legacy_prototype/` y `factura_0001.json` una vez confirmado con el desarrollador.
