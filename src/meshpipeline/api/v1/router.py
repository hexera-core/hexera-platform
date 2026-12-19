# Responsibility: Assemble the versioned API surface - which routers are mounted, under which prefix and tag.
# Boundaries: mounting only; every endpoint, schema and guard belongs to the module being mounted.
from fastapi import APIRouter

from meshpipeline.api.v1 import (
    account,
    admin_billing,
    admin_ops,
    admin_repair,
    api_keys,
    billing,
    chat,
    chat_card,
    client_config,
    credits,
    geometry,
    organization,
    projects,
    repair_review,
    simulation,
    stripe_webhook,
    upload,
    upload_direct,
    workspace,
    ws,
)

router = APIRouter(prefix="/api/v1")
router.include_router(upload.router,     prefix="/upload",     tags=["upload"])
# THE DIRECT UPLOAD, under the same prefix: a large file's bytes go straight to the object store,
# because a hosted front end refuses a request body over 32 MiB before the API sees it.
router.include_router(upload_direct.router, prefix="/upload", tags=["upload"])
router.include_router(client_config.router, prefix="/client-config", tags=["client-config"])
router.include_router(simulation.router, prefix="/simulation", tags=["simulation"])
# THE PROJECTS LIST: one row per part's conversation, its runs inside (application/projects.py)
router.include_router(projects.router,   prefix="/projects",   tags=["projects"])
# The repair review's three routes live beside the job they belong to, under the same prefix.
router.include_router(repair_review.router, prefix="/simulation", tags=["simulation"])
router.include_router(ws.router,         prefix="/ws",         tags=["stream"])
router.include_router(chat.router,       prefix="/chat",       tags=["chat"])
# THE PART'S ONE LIVE CARD: read at any moment; its Proceed is the one request that starts a build.
router.include_router(chat_card.router,  prefix="/chat",       tags=["chat"])
# THE WORKSPACE (contract workspace-v1): every route module in api/v1/workspace/, with full paths, so no prefix here.
router.include_router(workspace.router, tags=["workspace"])
router.include_router(credits.router,    prefix="/credits",    tags=["credits"])
router.include_router(organization.router, prefix="/organization", tags=["organization"])
# THE DATA-SUBJECT ROUTES: export and erasure of the caller's own account (privacy_service).
router.include_router(account.router,    prefix="/account",    tags=["account"])
router.include_router(api_keys.router,   prefix="/api-keys",   tags=["api-keys"])
router.include_router(geometry.router,   prefix="/geometry",   tags=["geometry"])
router.include_router(billing.router,    prefix="/billing",    tags=["billing"])
# THE CROSS-TENANT SURFACE, mounted apart from /billing because it is a different trust level, not a
# different noun: everything under /billing answers for ONE tenant and scopes on it, while these
# routes deliberately read across all of them behind their own credential (ADMIN_API_KEY).
router.include_router(admin_billing.router, prefix="/admin/billing", tags=["admin"])
router.include_router(admin_ops.router, prefix="/admin/ops", tags=["admin"])
# THE OPERATOR QUEUE, cross-tenant for the same reason as the two above: the people working it are
# this service's own staff, and the queue is one list over every customer's repair jobs. The
# customer-facing reads of those same rows are owner-scoped and belong to a different surface.
router.include_router(admin_repair.router, prefix="/admin/repair", tags=["admin"])
# THE WEBHOOK IS NOT UNDER /billing, deliberately. Everything under that prefix answers a proven
# caller presenting our credential; this one answers Stripe, which holds no credential of ours and
# authenticates by signature instead. Separate paths keep that difference visible to anyone reading
# the route table, and let a proxy or WAF treat the public endpoint differently from the private ones.
router.include_router(stripe_webhook.router, prefix="/webhooks/stripe", tags=["webhooks"])
