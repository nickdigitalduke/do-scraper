# Trustoo Excel Enrichment - n8n Workflow

Ontvangt een Excel bestand van de Trustoo scraper, verrijkt elk bedrijf, en stuurt een verrijkt Excel terug.

## Workflow Flow

```
┌──────────────────┐
│  Upload Excel    │  ← POST /webhook/enrich-excel
└────────┬─────────┘
         ↓
┌──────────────────┐
│   Read Excel     │  → Parse naar JSON rows
└────────┬─────────┘
         ↓
┌──────────────────┐
│  Parse Adressen  │  → Extract city per bedrijf
└────────┬─────────┘
         ↓
┌──────────────────┐
│  Loop Bedrijven  │  ← 1 per keer (rate limit)
└────────┬─────────┘
         ↓
┌──────────────────┐
│ Ad Hoc Data API  │  → Zoek op naam + plaats
└────────┬─────────┘
         ↓
    Gevonden?
    ├── Ja → Voeg enrichment toe
    └── Nee ↓
┌──────────────────┐
│ Google Places    │  → Fallback voor website/tel
└────────┬─────────┘
         ↓
    Gevonden?
    ├── Ja → Voeg partial data toe
    └── Nee → Geen verrijking
         ↓
┌──────────────────┐
│  Wait 0.5s       │  → Rate limiting
└────────┬─────────┘
         ↓
    [Terug naar Loop]
         ↓
┌──────────────────┐
│ Create Excel     │  → trustoo_verrijkt.xlsx
└────────┬─────────┘
         ↓
┌──────────────────┐
│ Return Excel     │  → Download response
└──────────────────┘
```

---

## Installatie

### 1. Importeer workflow
1. Open n8n → **Workflows** → **Import from file**
2. Selecteer `trustoo_excel_enrichment.json`

### 2. Configureer Credentials

#### Ad Hoc Data API (verplicht)
1. **Settings** → **Credentials** → **Add Credential**
2. Type: **Header Auth**
3. Naam: `Ad Hoc Data API`
4. Header Name: `ApiKey`
5. Header Value: `[jouw API key]`

#### Google Places API (optioneel, voor fallback)
1. **Settings** → **Credentials** → **Add Credential**
2. Type: **Query Auth**
3. Naam: `Google Places API`
4. Parameter Name: `key`
5. Parameter Value: `[jouw Google API key]`

### 3. Activeer workflow
Toggle **Active** aan (rechtsboven).

---

## Gebruik

### Via cURL
```bash
curl -X POST http://localhost:5678/webhook/enrich-excel \
  -F "file=@trustoo_export.xlsx" \
  -o trustoo_verrijkt.xlsx
```

### Via Python
```python
import requests

def enrich_excel_via_n8n(input_file: str, output_file: str, n8n_url: str = "http://localhost:5678/webhook/enrich-excel"):
    """Upload Excel, krijg verrijkte Excel terug."""
    with open(input_file, 'rb') as f:
        response = requests.post(
            n8n_url,
            files={'file': (input_file, f, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}
        )

    if response.status_code == 200:
        with open(output_file, 'wb') as out:
            out.write(response.content)
        print(f"✅ Verrijkt bestand opgeslagen: {output_file}")
        return True
    else:
        print(f"❌ Error: {response.status_code}")
        return False

# Gebruik
enrich_excel_via_n8n("trustoo_export.xlsx", "trustoo_verrijkt.xlsx")
```

---

## Output Kolommen

| Kolom | Bron | Beschrijving |
|-------|------|--------------|
| Naam | Trustoo | Bedrijfsnaam |
| Adres | Trustoo | Adres |
| Telefoon | Trustoo/Ad Hoc | Telefoonnummer |
| TrustScore | Trustoo | Review score |
| AantalReviews | Trustoo | Aantal reviews |
| ProfielURL | Trustoo | Link naar Trustoo profiel |
| **Email** | Ad Hoc Data | Email adres |
| **Website** | Ad Hoc/Google | Website URL |
| **Mobiel** | Ad Hoc Data | Mobiel nummer |
| **Contactpersoon** | Ad Hoc Data | Naam contactpersoon |
| **SBI_Code** | Ad Hoc Data | Branche code |
| **SBI_Omschrijving** | Ad Hoc Data | Branche |
| **Rechtsvorm** | Ad Hoc Data | BV, VOF, etc. |
| AdHocData_Verrijkt | Meta | Ja/Nee |
| Verrijking_Bron | Meta | Ad Hoc Data / Google / Geen |

---

## Rate Limiting

- Ad Hoc Data API: max 2 requests/seconde
- Workflow wacht 500ms tussen bedrijven
- 100 bedrijven ≈ 50 seconden

---

## Troubleshooting

### "No credentials found"
→ Controleer of credential naam exact `Ad Hoc Data API` is

### Timeout bij grote bestanden
→ Verhoog timeout in n8n settings of splits bestand

### Geen Google results
→ Google Places API key nodig + Billing enabled in Google Cloud
