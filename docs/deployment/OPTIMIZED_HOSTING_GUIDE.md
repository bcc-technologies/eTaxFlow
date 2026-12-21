# eTaxFlow — Guía de Despliegue Optimizado (Stateless & Bajo Costo)

Esta guía documenta las dos opciones de despliegue stateless habilitadas mediante `Dockerfile`, `gunicorn.conf.py`, `MEDIA_STORAGE_BACKEND=s3` y `DATABASE_CONN_MAX_AGE`, manteniendo intacto el límite de seguridad actual (`NOT_DGII_COMPLIANT`, `ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS=false`, `DGII_LIVE_TRANSPORT_ENABLED=false`, `SIGNING_ENABLED=false`).

---

## Opción A — Staging / MVP a \$0/mes (Google Cloud Run + Neon/Supabase + Cloudflare R2)

Ideal mientras el servicio sea de uso interno/intermitente y los endpoints DGII sigan deshabilitados.

### 1. Base de datos PostgreSQL (\$0/mes)
- Crear una base de datos en **Neon** (Free tier: 0.5 GB, auto-suspend sin bloqueo de 7 días) o **Supabase** (Free tier: 500 MB + PgBouncer).
- Copiar la cadena de conexión PostgreSQL con SSL (`DATABASE_URL`).
- Configurar `DATABASE_CONN_MAX_AGE=0` si se utiliza el *connection pooler* (PgBouncer / Neon Pooler).

### 2. Almacenamiento de archivos privados (\$0/mes)
- Crear un bucket privado en **Cloudflare R2** (Free tier: 10 GB almacenamiento, \$0 egress) o **Supabase Storage (S3)**.
- Inyectar en el gestor de secretos:
  - `MEDIA_STORAGE_BACKEND=s3`
  - `MEDIA_S3_BUCKET_NAME=<bucket>`
  - `MEDIA_S3_ENDPOINT_URL=https://<account_id>.r2.cloudflarestorage.com`
  - `MEDIA_S3_REGION_NAME=auto`
  - `MEDIA_S3_ACCESS_KEY_ID=<secret>`
  - `MEDIA_S3_SECRET_ACCESS_KEY=<secret>`
  - `MEDIA_S3_PRESIGNED_TTL=60`
  - `MEDIA_S3_REDIRECT_DOWNLOADS=true`

### 3. Cómputo scale-to-zero en Google Cloud Run (\$0/mes en uso moderado)
```bash
# Construir imagen y desplegar (0 instancias mínimas, 512 MiB RAM, 1 vCPU)
gcloud run deploy etaxflow-staging \
  --source . \
  --region us-east1 \
  --memory 512Mi \
  --cpu 1 \
  --min-instances 0 \
  --max-instances 3 \
  --concurrency 20 \
  --allow-unauthenticated
```
- Mapear el dominio `etaxflow.bcctechnologies.com.do` en Cloud Run (TLS automático en puerto 443).
- Ejecutar migraciones como **Cloud Run Job** controlado antes de activar tráfico:
  ```bash
  python manage.py migrate --noinput
  ```
- Configurar health checks en `/healthz` (liveness) y `/readyz` (readiness con check de BD).

---

## Opción B — Consolidado Multi-App / Preparado para DGII en Vivo (\$4.50–\$6/mes)

Ideal para consolidar varias apps internas de BCC en un solo servidor y contar con **IP estática fija y puerto 443 siempre activo** (sin cold starts) cuando inicie la certificación con la DGII.

1. Aprovisionar un VPS en **US-East** (p. ej. Hetzner CX22 Ashburn: 2 vCPU, 4 GB RAM, 40 GB NVMe).
2. Configurar DNS (`A` record) apuntando `etaxflow.bcctechnologies.com.do` a la IP estática del VPS y terminar HTTPS en **Caddy** o **Traefik** (renovación Let's Encrypt automática).
3. Crear un archivo `.env` fuera de Git con `SECRET_KEY`, credenciales de Postgres y `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS`.
4. Levantar el stack con `docker compose up -d --build`.
5. Configurar backups diarios cifrados de PostgreSQL (`pg_dump | gpg`) hacia Cloudflare R2.

---

## Verificación post-despliegue

```bash
curl -fsS https://etaxflow.bcctechnologies.com.do/healthz   # espera: 200 ok
curl -fsS https://etaxflow.bcctechnologies.com.do/readyz    # espera: 200 ok (BD conectada)
curl -i -X POST https://etaxflow.bcctechnologies.com.do/fe/recepcion/api/ecf \
  -H "Content-Type: application/xml" --data "<ECF/>"        # espera: 503 DISABLED
```
