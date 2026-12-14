"""
Ad Hoc Data API integratie module.
Verrijkt bedrijfsgegevens met data van Ad Hoc Data API.

API Documentatie: https://www.adhocdata.nl/external/api-documentatie/doc/nl-basis/1.0
"""

import os
import re
import requests
import time
from typing import Dict, List, Optional, Tuple


class AdHocDataAPI:
    """
    Client voor Ad Hoc Data API (nl-basis/1.0).

    API gebruikt POST requests met JSON body:
    - Action: "Preview" (gratis preview), "Get" (volledige data), "Count" (alleen tellen)
    - Conditions: Filters op velden
    - Fields: Welke velden terug te krijgen
    """

    BASE_URL = "https://api.adhocdata.nl"
    ENDPOINT = "/query/nl-basis/1.0"

    # Regex voor Nederlandse postcode (1234 AB of 1234AB)
    POSTCODE_REGEX = re.compile(r'\b([1-9]\d{3})\s*([A-Z]{2})\b', re.IGNORECASE)

    # Velden die we willen ophalen
    OUTPUT_FIELDS = [
        # Basis contact
        "EMAIL",        # Email adres
        "URL",          # Website
        "TELNR",        # Telefoonnummer
        "MOBIEL",       # Mobiel nummer
        # Contactpersoon
        "CPVOORL",      # Contactpersoon voorletters
        "CPTUSSENV",    # Contactpersoon tussenvoegsel
        "CPACHTER",     # Contactpersoon achternaam
        "CPFUNCTIE",    # Contactpersoon functie
        # Bedrijfsinfo
        "SBIHOOFDACT",  # SBI code
        "OMSHOOFDACT",  # SBI omschrijving
        "RECHTSVORM",   # BV, VOF, Eenmanszaak, etc.
        "AANTALWP",     # Aantal werknemers
        "OPRICHTINGSDATUM",  # Oprichtingsdatum
        # Online aanwezigheid
        "LINKEDIN",     # Heeft LinkedIn
        "FACEBOOK",     # Heeft Facebook
        "TWITTER",      # Heeft Twitter
        "WEBSHOP",      # Heeft webshop
    ]

    def __init__(self, api_key: Optional[str] = None, debug: bool = False):
        """
        Initialiseer Ad Hoc Data API client.

        Args:
            api_key: API key voor authenticatie. Als None, wordt AD_HOC_DATA_API_KEY uit environment gehaald.
            debug: Als True, print extra debug informatie.
        """
        self.api_key = api_key or os.getenv('AD_HOC_DATA_API_KEY')
        self.debug = debug

        if not self.api_key:
            raise ValueError("AD_HOC_DATA_API_KEY niet gevonden. Zet deze in .env of environment variables.")

        self.session = requests.Session()
        # Ad Hoc Data gebruikt ApiKey header (niet Authorization Bearer!)
        self.session.headers.update({
            'ApiKey': self.api_key,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        })

        # Statistieken bijhouden
        self.stats = {
            'total': 0,
            'success': 0,
            'no_postcode': 0,
            'no_results': 0,
            'api_error': 0
        }

    @classmethod
    def extract_postcode(cls, address: str) -> Optional[str]:
        """
        Extraheer Nederlandse postcode uit adres string.

        Args:
            address: Adres string (bijv. "Hoofdstraat 1, 1234 AB Amsterdam")

        Returns:
            Postcode zonder spatie (bijv. "1234AB") of None als niet gevonden
        """
        if not address:
            return None

        match = cls.POSTCODE_REGEX.search(address)
        if match:
            return f"{match.group(1)}{match.group(2).upper()}"
        return None

    @classmethod
    def extract_city(cls, address: str) -> Optional[str]:
        """
        Extraheer plaatsnaam uit adres string.

        Args:
            address: Adres string (bijv. "Hoofdstraat 1, Amsterdam" of "Hoofdstraat 1, 1234 AB Amsterdam")

        Returns:
            Plaatsnaam of None als niet gevonden
        """
        if not address:
            return None

        # Probeer stad te vinden na de komma
        if ',' in address:
            parts = address.split(',')
            if len(parts) >= 2:
                city_part = parts[-1].strip()
                # Verwijder eventuele postcode uit city_part
                city_part = cls.POSTCODE_REGEX.sub('', city_part).strip()
                if city_part:
                    return city_part
        return None

    @classmethod
    def parse_address(cls, address: str) -> Dict:
        """
        Parse Trustoo adres naar componenten.

        Args:
            address: Adres string (bijv. "Rondebeltweg 22, Almere")

        Returns:
            Dict met {"street": str, "house_number": str, "city": str, "postcode": str}
        """
        result = {"street": None, "house_number": None, "city": None, "postcode": None}

        if not address:
            return result

        # Probeer postcode te extraheren (indien aanwezig)
        result["postcode"] = cls.extract_postcode(address)

        # Geen komma = kan niet goed parsen
        if ',' not in address:
            return result

        parts = address.split(',')

        # Laatste deel is de stad (verwijder eventuele postcode)
        city_part = parts[-1].strip()
        city_part = cls.POSTCODE_REGEX.sub('', city_part).strip()
        if city_part:
            result["city"] = city_part

        # Eerste deel is straat + huisnummer
        street_part = parts[0].strip()

        # Regex: "Straatnaam 123" of "Straatnaam 123a" of "Straatnaam 123-125"
        match = re.match(r'^(.+?)\s+(\d+[a-zA-Z0-9\-]*)$', street_part)
        if match:
            result["street"] = match.group(1).strip()
            result["house_number"] = match.group(2)
        else:
            # Geen huisnummer gevonden, gebruik hele string als straat
            result["street"] = street_part

        return result

    def _build_query(self, company_name: str, address_parts: Optional[Dict] = None) -> Dict:
        """
        Bouw de API query voor het zoeken van een bedrijf.
        Gebruikt STRIKTE MATCHING op alle beschikbare adresvelden.

        Args:
            company_name: Bedrijfsnaam om te zoeken
            address_parts: Dict met {"street", "house_number", "city", "postcode"}

        Returns:
            Dict met de API query body
        """
        conditions = []

        # Zoek op bedrijfsnaam (CONTAINS voor partial match)
        conditions.append({
            "Field": "FANAAM",
            "Type": "CONTAINS",
            "Value": company_name
        })

        # Zoek op beschikbare adresvelden (STRAAT/HUISNR geven API errors)
        if address_parts:
            # Postcode heeft hoogste prioriteit (meest uniek)
            if address_parts.get("postcode"):
                conditions.append({
                    "Field": "POSTCODE",
                    "Type": "IS",
                    "Value": address_parts["postcode"].upper().replace(" ", "")
                })

            # Plaats als fallback
            if address_parts.get("city"):
                conditions.append({
                    "Field": "PLAATS",
                    "Type": "IS",
                    "Value": address_parts["city"]
                })

        return {
            "Action": "Get",  # Get geeft volledige data (EMAIL, URL, etc.)
            "Take": 5,  # Max 5 resultaten
            "Skip": 0,
            "Fields": self.OUTPUT_FIELDS,
            "Conditions": conditions
        }

    def lookup(self, company_name: str, address_parts: Optional[Dict] = None) -> Tuple[Optional[Dict], str]:
        """
        Voer een lookup uit op de Ad Hoc Data API.
        Gebruikt STRIKTE MATCHING op alle beschikbare adresvelden.

        Args:
            company_name: Bedrijfsnaam om te zoeken
            address_parts: Dict met {"street", "house_number", "city", "postcode"}

        Returns:
            Tuple van (resultaat dict of None, status message)
        """
        url = f"{self.BASE_URL}{self.ENDPOINT}"
        query = self._build_query(company_name, address_parts)

        try:
            if self.debug:
                print(f"   🔍 API call: {url}")
                print(f"      Query: {query}")

            response = self.session.post(url, json=query, timeout=15)

            if self.debug:
                print(f"      Status: {response.status_code}")

            if response.status_code == 200:
                data = response.json()

                if self.debug:
                    print(f"      Result: {data.get('result', 'unknown')}")

                # Check voor success
                if data.get('result') == 'success':
                    return data, "success"
                else:
                    return None, f"api_result_{data.get('result', 'unknown')}"

            elif response.status_code == 401:
                return None, "api_key_invalid"
            elif response.status_code == 403:
                return None, "api_key_forbidden"
            elif response.status_code == 415:
                return None, "content_type_error"
            elif response.status_code == 429:
                return None, "rate_limited"
            else:
                if self.debug:
                    print(f"      Error: {response.status_code} - {response.text[:200]}")
                return None, f"http_error_{response.status_code}"

        except requests.exceptions.Timeout:
            return None, "timeout"
        except requests.exceptions.ConnectionError:
            return None, "connection_error"
        except requests.exceptions.RequestException as e:
            if self.debug:
                print(f"      Exception: {str(e)}")
            return None, "request_error"
        except Exception as e:
            if self.debug:
                print(f"      Unexpected error: {str(e)}")
            return None, "unknown_error"

    def _extract_company_data(self, api_data: Dict) -> Dict:
        """
        Extraheer relevante velden uit API response.

        Args:
            api_data: Dict met API response data (een bedrijfsrecord)

        Returns:
            Dict met geëxtraheerde velden
        """
        extracted = {}

        # Website
        url = api_data.get('URL', '')
        if url:
            # Voeg http:// toe als nodig
            if url and not url.startswith('http'):
                url = f"http://{url}"
            extracted['Website'] = url

        # Email
        email = api_data.get('EMAIL', '')
        if email:
            extracted['Email'] = email

        # Telefoon (combineer TELNR of maak van TELNET+TELABO)
        telnr = api_data.get('TELNR', '')
        if not telnr:
            telnet = api_data.get('TELNET', '')
            telabo = api_data.get('TELABO', '')
            if telnet and telabo:
                telnr = f"{telnet}-{telabo}"
        if telnr:
            extracted['Telefoon'] = telnr

        # Mobiel
        mobiel = api_data.get('MOBIEL', '')
        if mobiel:
            extracted['Mobiel'] = mobiel

        # Contactpersoon (combineer voor, tussen, achter)
        voorl = api_data.get('CPVOORL', '') or ''
        tussen = api_data.get('CPTUSSENV', '') or ''
        achter = api_data.get('CPACHTER', '') or ''
        contact_parts = [voorl, tussen, achter]
        contact = ' '.join(p for p in contact_parts if p).strip()
        if contact:
            extracted['Contactpersoon'] = contact

        # Contactpersoon functie
        cpfunctie = api_data.get('CPFUNCTIE', '')
        if cpfunctie:
            extracted['Contactpersoon_Functie'] = cpfunctie

        # SBI Code en omschrijving
        sbi = api_data.get('SBIHOOFDACT', '')
        if sbi:
            extracted['SBI_Code'] = sbi

        sbi_oms = api_data.get('OMSHOOFDACT', '')
        if sbi_oms:
            extracted['SBI_Omschrijving'] = sbi_oms

        # Bedrijfsinfo
        rechtsvorm = api_data.get('RECHTSVORM', '')
        if rechtsvorm:
            extracted['Rechtsvorm'] = rechtsvorm

        aantalwp = api_data.get('AANTALWP', '')
        if aantalwp:
            extracted['Aantal_Werknemers'] = aantalwp

        oprichtingsdatum = api_data.get('OPRICHTINGSDATUM', '')
        if oprichtingsdatum:
            extracted['Oprichtingsdatum'] = oprichtingsdatum

        # Online aanwezigheid
        if api_data.get('LINKEDIN'):
            extracted['LinkedIn'] = 'Ja'
        if api_data.get('FACEBOOK'):
            extracted['Facebook'] = 'Ja'
        if api_data.get('TWITTER'):
            extracted['Twitter'] = 'Ja'
        if api_data.get('WEBSHOP'):
            extracted['Webshop'] = 'Ja'

        return extracted

    def _find_best_match(self, results: List[Dict], company_name: str, postcode: Optional[str]) -> Optional[Dict]:
        """
        Vind de beste match uit meerdere resultaten.

        Args:
            results: Lijst van resultaten
            company_name: Originele bedrijfsnaam
            postcode: Originele postcode

        Returns:
            Beste match of None
        """
        if not results:
            return None

        if len(results) == 1:
            return results[0]

        company_name_lower = company_name.lower()

        for result in results:
            result_name = (result.get('FANAAM') or '').lower()
            result_postcode = (result.get('POSTCODE') or '').upper().replace(' ', '')

            # Exacte naam match heeft prioriteit
            if result_name == company_name_lower:
                return result

            # Postcode match als beschikbaar
            if postcode and result_postcode == postcode.upper().replace(' ', ''):
                return result

        # Fallback: eerste resultaat
        return results[0]

    def enrich_company(self, company_data: Dict) -> Dict:
        """
        Verrijk bedrijfsgegevens met data van Ad Hoc Data API.

        Args:
            company_data: Dict met bedrijfsgegevens (moet 'Naam' en 'Adres' bevatten)

        Returns:
            Verrijkt dict met extra velden
        """
        enriched = company_data.copy()
        self.stats['total'] += 1

        company_name = company_data.get('Naam', '')
        company_address = company_data.get('Adres', '')

        # Valideer input
        if not company_name or company_name == "Niet gevonden":
            enriched['AdHocData_Verrijkt'] = 'Nee (geen naam)'
            enriched.setdefault('Email', '')
            enriched.setdefault('Contactpersoon', '')
            return enriched

        # Parse adres naar componenten (straat, huisnummer, plaats, postcode)
        address_parts = self.parse_address(company_address)

        if not address_parts.get("postcode"):
            self.stats['no_postcode'] += 1

        if self.debug:
            print(f"   📍 Adres parsed: {address_parts}")

        # Voer lookup uit met STRIKTE MATCHING op alle adresvelden
        result, status = self.lookup(company_name, address_parts)

        if status != "success" or not result:
            if 'error' in status or status in ['api_key_invalid', 'api_key_forbidden']:
                self.stats['api_error'] += 1
            else:
                self.stats['no_results'] += 1
            enriched['AdHocData_Verrijkt'] = f'Nee ({status})'
            enriched.setdefault('Email', '')
            enriched.setdefault('Contactpersoon', '')
            return enriched

        # Parse response
        response_data = result.get('response', {})
        records = response_data.get('data', [])

        if not records:
            self.stats['no_results'] += 1
            enriched['AdHocData_Verrijkt'] = 'Nee (geen resultaten)'
            enriched.setdefault('Email', '')
            enriched.setdefault('Contactpersoon', '')
            return enriched

        # Vind beste match
        best_match = self._find_best_match(records, company_name, address_parts.get("postcode"))

        if not best_match:
            self.stats['no_results'] += 1
            enriched['AdHocData_Verrijkt'] = 'Nee (geen match)'
            enriched.setdefault('Email', '')
            enriched.setdefault('Contactpersoon', '')
            return enriched

        # Extraheer en voeg velden toe
        extracted = self._extract_company_data(best_match)

        self.stats['success'] += 1

        # Website
        if extracted.get('Website'):
            enriched['Website'] = extracted['Website']

        # Telefoon (alleen overschrijven als we geen hebben)
        if extracted.get('Telefoon') and (not enriched.get('Telefoon') or enriched.get('Telefoon') == "Niet vermeld"):
            enriched['Telefoon'] = extracted['Telefoon']

        # Email
        enriched['Email'] = extracted.get('Email', '')

        # Mobiel
        if extracted.get('Mobiel'):
            enriched['Mobiel'] = extracted['Mobiel']

        # Contactpersoon
        enriched['Contactpersoon'] = extracted.get('Contactpersoon', '')
        if extracted.get('Contactpersoon_Functie'):
            enriched['Contactpersoon_Functie'] = extracted['Contactpersoon_Functie']

        # SBI Code en omschrijving
        enriched['SBI_Code'] = extracted.get('SBI_Code', '')
        enriched['SBI_Omschrijving'] = extracted.get('SBI_Omschrijving', '')

        # Bedrijfsinfo
        if extracted.get('Rechtsvorm'):
            enriched['Rechtsvorm'] = extracted['Rechtsvorm']
        if extracted.get('Aantal_Werknemers'):
            enriched['Aantal_Werknemers'] = extracted['Aantal_Werknemers']
        if extracted.get('Oprichtingsdatum'):
            enriched['Oprichtingsdatum'] = extracted['Oprichtingsdatum']

        # Online aanwezigheid
        if extracted.get('LinkedIn'):
            enriched['LinkedIn'] = extracted['LinkedIn']
        if extracted.get('Facebook'):
            enriched['Facebook'] = extracted['Facebook']
        if extracted.get('Twitter'):
            enriched['Twitter'] = extracted['Twitter']
        if extracted.get('Webshop'):
            enriched['Webshop'] = extracted['Webshop']

        enriched['AdHocData_Verrijkt'] = 'Ja'

        return enriched

    def enrich_companies_batch(self, companies: List[Dict], delay: float = 0.5) -> List[Dict]:
        """
        Verrijk een lijst van bedrijven met Ad Hoc Data.

        Args:
            companies: Lijst van bedrijfsdicts
            delay: Wachtijd tussen requests (rate limiting, API limiet is 2/sec)

        Returns:
            Lijst van verrijkte bedrijfsdicts
        """
        enriched_companies = []
        total = len(companies)

        print(f"\n🔄 Verrijken van {total} bedrijven met Ad Hoc Data...")

        for i, company in enumerate(companies, 1):
            enriched = self.enrich_company(company)
            enriched_companies.append(enriched)

            # Progress update elke 10 bedrijven
            if i % 10 == 0 or i == total:
                success_rate = (self.stats['success'] / i * 100) if i > 0 else 0
                print(f"   📊 {i}/{total} verwerkt ({success_rate:.0f}% verrijkt)")

            # Rate limiting (API limiet is 2/sec, dus 0.5s delay)
            if i < total:
                time.sleep(delay)

        # Print statistieken
        print(f"\n📈 Verrijking statistieken:")
        print(f"   ✅ Succesvol verrijkt: {self.stats['success']}/{self.stats['total']}")
        print(f"   ⚠️ Geen postcode: {self.stats['no_postcode']}")
        print(f"   ❌ Geen resultaten: {self.stats['no_results']}")
        print(f"   🔴 API errors: {self.stats['api_error']}")

        return enriched_companies

    def close(self):
        """Sluit de session."""
        self.session.close()


def enrich_with_ad_hoc_data(companies: List[Dict], api_key: Optional[str] = None, debug: bool = False) -> List[Dict]:
    """
    Helper functie om bedrijven te verrijken met Ad Hoc Data.

    Args:
        companies: Lijst van bedrijfsdicts
        api_key: Optionele API key
        debug: Print debug informatie

    Returns:
        Lijst van verrijkte bedrijfsdicts
    """
    try:
        api = AdHocDataAPI(api_key=api_key, debug=debug)
        enriched = api.enrich_companies_batch(companies)
        api.close()
        return enriched
    except ValueError as e:
        print(f"⚠️ Ad Hoc Data API configuratie fout: {str(e)}")
        print("   Bedrijven worden opgeslagen zonder verrijking.")
        return companies
    except Exception as e:
        print(f"⚠️ Kon Ad Hoc Data API niet gebruiken: {str(e)}")
        print("   Bedrijven worden opgeslagen zonder verrijking.")
        return companies


# Test functie
if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()

    # Test postcode extractie
    test_addresses = [
        "Hoofdstraat 1, 1234 AB Amsterdam",
        "Kerkweg 23, 5678CD Rotterdam",
        "Plein 45 9012 EF Den Haag",
        "Geen postcode hier",
    ]

    print("Test postcode extractie:")
    for addr in test_addresses:
        pc = AdHocDataAPI.extract_postcode(addr)
        print(f"  '{addr}' -> {pc}")

    # Test API
    print("\nTest API lookup:")
    try:
        api = AdHocDataAPI(debug=True)

        # Test met een bekend bedrijf
        test_company = {
            'Naam': 'Ad Hoc Data',
            'Adres': 'Koninginnegracht 46, 2514 AD Den Haag'
        }

        print(f"\nZoeken naar: {test_company['Naam']}")
        result = api.enrich_company(test_company)
        print(f"\nResultaat:")
        for key, value in result.items():
            if value and key != 'Adres':
                print(f"  {key}: {value}")

        api.close()
    except ValueError as e:
        print(f"API key niet geconfigureerd: {e}")
