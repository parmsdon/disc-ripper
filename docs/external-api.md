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

Returns the DVD collection as a JSON array, one object per My Movies title,
sorted alphabetically by title. Only DVDs matched to a My Movies catalog entry
are included; unmatched discs are omitted.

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
    "imdb_id": "tt0120737",
    "format": "DVD",
    "location": "#748",
    "edition": "Extended Edition",
    "discs": [748]
  }
]
```

#### Field reference

| Field | Type | Notes |
|-------|------|-------|
| `id` | integer | Stable identifier. The My Movies numeric title ID when available, otherwise the lowest internal disc ID in the group. |
| `title` | string | Movie title as stored in My Movies. |
| `year` | integer \| null | Production year from My Movies. |
| `type` | string | Always `"movie"` for DVD titles. |
| `imdb_id` | string \| null | IMDb ID in `tt` format, e.g. `"tt0073195"`. Null if not in My Movies or if the stored value is a placeholder (empty, whitespace-only, or `tt` followed only by zeros such as `tt0000000`). |
| `tmdb_id` | integer | Only present when a TMDb ID is already held in the catalog. Omitted otherwise. |
| `format` | string | Always `"DVD"` for the current implementation. |
| `location` | string \| null | Shelf position formatted as `"#192"`. Null if no shelf number is recorded. |
| `edition` | string \| null | Edition text from My Movies, e.g. `"Two-Disc Edition"`. Null for a standard release. |
| `discs` | array of integer | Shelf numbers for all physical discs belonging to this title. Typically one element; empty when no shelf number is recorded. |

#### Error responses

| Status | Meaning |
|--------|---------|
| 401 | Key configured but `X-API-Key` header is absent or incorrect. |
| 404 | Endpoint disabled (no key configured) or wrong path. |
