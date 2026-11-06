#!/usr/bin/env python3
"""
Modern JustETF Scraper - Uses data-testid attributes for robust parsing
"""
import os
import gzip
import re
from urllib.request import Request, urlopen
from html.parser import HTMLParser
from typing import Dict, List, Optional, Any


class JustETFParser(HTMLParser):
    """HTML Parser that extracts data from JustETF using data-testid attributes"""
    
    def __init__(self):
        super().__init__()
        self.data = {
            'name': None,
            'ticker': None,
            'isin': None,
            'top_holdings_pct': None,
            'num_holdings': None,
            'holdings': [],  # List of (name, percentage)
            'countries': [],  # List of (name, percentage)
            'sectors': [],  # List of (name, percentage)
            'general': {}  # Dict of general info
        }
        self._current_tag = None
        self._current_attrs = {}
        self._in_title = False
        self._current_holding_name = None
        self._current_country_name = None
        self._current_sector_name = None
        self._current_general_label = None
        
    def handle_starttag(self, tag, attrs):
        self._current_tag = tag
        self._current_attrs = dict(attrs)
        
        testid = self._current_attrs.get('data-testid', '')
        
        # Title contains name and ticker
        if tag == 'title':
            self._in_title = True
            
        # Top holdings
        elif testid == 'tl_etf-holdings_top-holdings_link_name':
            self._current_holding_name = ''
        elif testid == 'tl_etf-holdings_top-holdings_value_percentage' and self._current_holding_name:
            # We'll get the percentage in handle_data
            pass
            
        # Countries
        elif testid == 'tl_etf-holdings_countries_value_name':
            self._current_country_name = ''
        elif testid == 'tl_etf-holdings_countries_value_percentage' and self._current_country_name:
            pass
            
        # Sectors
        elif testid == 'tl_etf-holdings_sectors_value_name':
            self._current_sector_name = ''
        elif testid == 'tl_etf-holdings_sectors_value_percentage' and self._current_sector_name:
            pass
            
        # General data - labels
        elif testid and testid.startswith('etf-basics_label_'):
            self._current_general_label = testid.replace('etf-basics_label_', '').replace('-', ' ').title()
        # General data - values
        elif testid and testid.startswith('tl_etf-basics_value_'):
            key = testid.replace('tl_etf-basics_value_', '').replace('-', ' ').title()
            # Value will come in handle_data
            
        # Top holdings weight and count
        elif testid == 'tl_etf-holdings_top-holdings_weight':
            pass
        elif testid == 'tl_etf-holdings_top-holdings_count':
            pass
            
    def handle_data(self, data):
        data = data.strip()
        if not data:
            return
            
        testid = self._current_attrs.get('data-testid', '')
        
        if self._in_title and self._current_tag == 'title':
            # Format: "iShares Core MSCI World UCITS ETF USD (Acc) | IWDA | IE00B4L5Y983"
            parts = [p.strip() for p in data.split('|')]
            if len(parts) >= 3:
                self.data['name'] = parts[0]
                self.data['ticker'] = parts[1]
                self.data['isin'] = parts[2]
            elif len(parts) == 2:
                self.data['name'] = parts[0]
                self.data['ticker'] = parts[1]
            self._in_title = False
            
        # Top holdings percentage
        elif testid == 'tl_etf-holdings_top-holdings_value_percentage' and self._current_holding_name:
            self.data['holdings'].append((self._current_holding_name, data))
            self._current_holding_name = None
            
        # Holdings name
        elif self._current_holding_name is not None and testid == 'tl_etf-holdings_top-holdings_link_name':
            self._current_holding_name = data
            
        # Countries
        elif testid == 'tl_etf-holdings_countries_value_percentage' and self._current_country_name:
            self.data['countries'].append((self._current_country_name, data))
            self._current_country_name = None
        elif self._current_country_name is not None and testid == 'tl_etf-holdings_countries_value_name':
            self._current_country_name = data
            
        # Sectors
        elif testid == 'tl_etf-holdings_sectors_value_percentage' and self._current_sector_name:
            self.data['sectors'].append((self._current_sector_name, data))
            self._current_sector_name = None
        elif self._current_sector_name is not None and testid == 'tl_etf-holdings_sectors_value_name':
            self._current_sector_name = data
            
        # Top holdings weight
        elif testid == 'tl_etf-holdings_top-holdings_weight':
            self.data['top_holdings_pct'] = data
            
        # Number of holdings
        elif testid == 'tl_etf-holdings_top-holdings_count':
            # Format: "out of 1,249"
            match = re.search(r'[\d,]+', data)
            if match:
                self.data['num_holdings'] = match.group().replace(',', '')
                
        # General data values
        elif testid and testid.startswith('tl_etf-basics_value_'):
            key = testid.replace('tl_etf-basics_value_', '').replace('-', ' ').title()
            self.data['general'][key] = data
            
    def handle_endtag(self, tag):
        self._current_tag = None
        self._current_attrs = {}


def fetch_etf_html(isin: str, language: str = 'en') -> str:
    """Fetch ETF HTML from JustETF"""
    url = f"https://www.justetf.com/{language}/etf-profile.html?isin={isin.upper()}#overview"
    
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9,it;q=0.8',
        'Accept-Encoding': 'gzip, deflate, br',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Sec-Fetch-User': '?1',
        'Cache-Control': 'max-age=0',
    }
    
    req = Request(url, headers=headers)
    with urlopen(req, timeout=30) as response:
        content = response.read()
        if content[:2] == b'\x1f\x8b':
            content = gzip.decompress(content)
        return content.decode('utf-8')


def parse_etf(html: str) -> Dict[str, Any]:
    """Parse ETF data from HTML"""
    parser = JustETFParser()
    parser.feed(html)
    return parser.data


def format_output(data: Dict[str, Any], language: str = 'en') -> str:
    """Format parsed data as readable string"""
    output = []
    output.append("=" * 60)
    output.append(f"ETF DATA ({language.upper()})")
    output.append("=" * 60)
    
    if data['name']:
        output.append(f"\nName: {data['name']}")
    if data['ticker']:
        output.append(f"Ticker: {data['ticker']}")
    if data['isin']:
        output.append(f"ISIN: {data['isin']}")
        
    if data['num_holdings'] and data['top_holdings_pct']:
        output.append(f"\nHoldings: {data['num_holdings']} total, Top 10: {data['top_holdings_pct']}")
        
    if data['holdings']:
        output.append("\nTop 10 Holdings:")
        for name, pct in data['holdings']:
            output.append(f"  {name}: {pct}")
            
    if data['countries']:
        output.append("\nCountries:")
        for name, pct in data['countries']:
            output.append(f"  {name}: {pct}")
            
    if data['sectors']:
        output.append("\nSectors:")
        for name, pct in data['sectors']:
            output.append(f"  {name}: {pct}")
            
    if data['general']:
        output.append("\nGeneral Information:")
        for key, value in data['general'].items():
            output.append(f"  {key}: {value}")
            
    output.append("\n" + "=" * 60)
    return "\n".join(output)


def main():
    import sys
    
    # Default test ISINs
    test_isins = [
        ("IE00B4L5Y983", "en"),  # iShares Core MSCI World
        ("IE00B4L5Y983", "it"),  # Italian version
        ("IE00B4ND3602", "en"),  # iShares Physical Gold ETC (different structure)
    ]
    
    if len(sys.argv) > 1:
        isin = sys.argv[1].upper()
        lang = sys.argv[2].lower() if len(sys.argv) > 2 else 'en'
        test_isins = [(isin, lang)]
    
    for isin, lang in test_isins:
        print(f"\n{'='*60}")
        print(f"Fetching {isin} ({lang})...")
        print(f"{'='*60}")
        
        try:
            html = fetch_etf_html(isin, lang)
            print(f"Downloaded {len(html)} characters")
            
            # Save for debugging
            with open(f"../resources/etf_{isin}_{lang}.html", 'w', encoding='utf-8') as f:
                f.write(html)
            
            data = parse_etf(html)
            print(format_output(data, lang))
            
        except Exception as e:
            print(f"ERROR: {e}")
            import traceback
            traceback.print_exc()


if __name__ == "__main__":
    main()