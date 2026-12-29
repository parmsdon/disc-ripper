# External API

The external API exposes a small read-only interface for other programs to
query the DVD collection. It is completely separate from the internal API used
by the React frontend.

## Authentication

Every request must include an API key in the `X-API-Key` header.

- The key is a long random string stored in `config/<env>.yaml` under
  `external_api.api_key`. It is never logged.
- If the key is missing or empty in the config, the endpoint returns **404**
  (not 401) so that its existence is not revealed to callers without the key.
- If the key is configured but the `X-API-Key` header is absent or wrong,
  the endpoint returns **401**.
- Use different keys for dev and prod.
- Generate a key:
  ```
  python3 -c "import secrets; print(secrets.token_urlsafe(32))"
  ```
- Add it to `config/dev.yaml` (and `config/prod.yaml` on the prod host):
  ```yaml
  external_api:
    api_key: "your-secret-key-here"
  ```

## Endpoints

### `GET /api/v1/collection`

Returns the DVD collection as a JSON array, one object per title, sorted
alphabetically by title.

- **Matched** entries: DVDs linked to a My Movies catalog entry. `"matched": true`.
- **Unmatched** entries: DVDs not yet matched to My Movies (still physical media).
  `"matched": false`, `"imdb_id": null`, `"location": null`, `"discs": []`.

#### Request

```
GET /api/v1/collection HTTP/1.1
X-API-Key: your-secret-key-here
```

#### Example — curl

```bash
curl -s -H "X-API-Key: your-secret-key-here" \
     http://localhost:5000/api/v1/collection | python3 -m json.tool
```

#### Response — 200 OK

```json
[
  {
    "id": 4821,
    "title": "Jaws",
    "year": 1975,
    "type": "movie",
    "matched": true,
    "imdb_id": "tt0073195",
    "format": "DVD",
    "location": "#192",
    "edition": null,
    "discs": [192]
  },
  {
    "id": 5103,
    "title": "The Lord of the Rings: The Fellowship of the Ring",
    "year": 2001,
    "type": "movie",
    "matched": true,
    "imdb_id": "tt0120737",
    "format": "DVD",
    "location": "#748",
    "edition": "Extended Edition",
    "discs": [748]
  },
  {
    "id": "disc-312",
    "title": "MYSTERY_DISC",
    "year": null,
    "type": "movie",
    "matched": false,
    "imdb_id": null,
    "format": "DVD",
    "location": null,
    "edition": null,
    "discs": []
  }
]
```

#### Field reference

| Field | Type | Notes |
|-------|------|-------|
| `id` | integer or string | Matched: My Movies numeric title ID when available, else lowest internal disc ID. Unmatched: `"disc-<id>"`. |
| `title` | string \| null | Matched: title from My Movies. Unmatched: working title if assigned, else ISO volume label. |
| `year` | integer \| null | Production year from My Movies. Always null for unmatched entries. |
| `type` | string | Always `"movie"`. |
| `matched` | boolean | `true` if linked to a My Movies catalog entry, `false` otherwise. |
| `imdb_id` | string \| null | IMDb ID in `tt` format, e.g. `"tt0073195"`. Null if not in My Movies or unmatched. |
| `tmdb_id` | integer | Only present on matched entries when a TMDb ID is already held in the catalog. Omitted otherwise. |
| `format` | string | Always `"DVD"`. |
| `location` | string \| null | Shelf position formatted as `"#192"`. Null for unmatched entries or when no shelf number is recorded. |
| `edition` | string \| null | Edition text from My Movies, e.g. `"Two-Disc Edition"`. Null for a standard release or unmatched entries. |
| `discs` | array of integer | Shelf numbers for all physical discs belonging to this title. Empty for unmatched entries or when no shelf number is recorded. |

#### Error responses

| Status | Meaning |
|--------|---------|
| 401 | Key configured but `X-API-Key` header is absent or incorrect. |
| 404 | Endpoint disabled (no key configured) or wrong path. |
