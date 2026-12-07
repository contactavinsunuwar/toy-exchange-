# Local Toy Exchange MVP

## Run locally

1. Create and activate a Python virtual environment.
2. Install dependencies:

   pip install -r requirements.txt

3. Set a stable application secret and optional admin account:

   export APP_SECRET='replace-with-a-long-random-secret'
   export ADMIN_EMAIL='admin@example.com'
   export ADMIN_PASSWORD='replace-with-a-strong-password'

4. Start the app:

   uvicorn app:app --reload

5. Open http://127.0.0.1:8000

For production behind HTTPS, set COOKIE_SECURE=1.

## Current MVP flow

- Register and sign in with email/password.
- List a toy with 3-8 photos.
- Grade toy condition through the configured vision model, or the built-in fake grader when VISION_MODEL is unset.
- Browse and claim listed toys.
- View exchange and points history.
- Rate completed exchanges.
- Donate points to another household or the community fund.
- Admin accounts can review flagged toys and issue community-fund grants.

## Toy photo storage

Uploaded JPEG, PNG, and WebP toy photos are persisted on disk and referenced by the existing `toy_photo` table.

- Default directory: `./uploads`
- Override it with `UPLOAD_DIR`, for example: `export UPLOAD_DIR='/var/lib/toy-exchange/uploads'`
- Production deployments should mount `UPLOAD_DIR` on persistent storage and include it in backups.
- Browse results expose a cover photo, and `GET /toys/{toy_id}` returns the toy photo gallery.

## Browse search and filters
The Browse screen now supports title search, condition tier, maximum point price, and sorting by newest, price, or name. The `GET /toys` API accepts `q`, `tier`, `max_price`, `sort`, and `limit` query parameters.