"""
PubMed Central API Integration

This script provides real-time access to PubMed medical literature
using the NCBI E-utilities API.

Features:
- Search PubMed for relevant medical articles
- Fetch abstracts and metadata
- Optional: Generate embeddings for vector store
- Rate limiting and API key support

API Documentation: https://www.ncbi.nlm.nih.gov/books/NBK25501/
"""

import os
import json
import urllib.request
import urllib.parse
from pathlib import Path
import logging
from typing import List, Dict, Optional
import time
import xml.etree.ElementTree as ET

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class PubMedAPI:
    """Interface to PubMed E-utilities API"""
    
    def __init__(self, email: str, api_key: Optional[str] = None):
        self.email = email
        self.api_key = api_key
        self.base_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        
        # Rate limits: 3 req/sec without key, 10 req/sec with key
        self.rate_limit = 0.1 if api_key else 0.34
        
        project_root = Path(__file__).parent.parent
        self.data_dir = project_root / "data" / "pubmed"
        self.data_dir.mkdir(parents=True, exist_ok=True)
    
    def search(self, query: str, max_results: int = 100) -> List[str]:
        """Search PubMed and return list of PMIDs"""
        logger.info(f"Searching PubMed: '{query}'")
        
        params = {
            'db': 'pubmed',
            'term': query,
            'retmax': max_results,
            'retmode': 'json',
            'email': self.email
        }
        
        if self.api_key:
            params['api_key'] = self.api_key
        
        url = f"{self.base_url}/esearch.fcgi"
        query_url = url + '?' + urllib.parse.urlencode(params)
        
        try:
            with urllib.request.urlopen(query_url) as response:
                data = json.loads(response.read().decode())
                pmids = data.get('esearchresult', {}).get('idlist', [])
                logger.info(f"Found {len(pmids)} articles")
                return pmids
        except Exception as e:
            logger.error(f"Search failed: {e}")
            return []
    
    def fetch_abstracts(self, pmids: List[str]) -> List[Dict]:
        """Fetch abstracts for given PMIDs"""
        logger.info(f"Fetching {len(pmids)} abstracts...")
        
        articles = []
        
        # Process in batches of 200 (API limit)
        batch_size = 200
        for i in range(0, len(pmids), batch_size):
            batch = pmids[i:i+batch_size]
            
            params = {
                'db': 'pubmed',
                'id': ','.join(batch),
                'retmode': 'xml',
                'email': self.email
            }
            
            if self.api_key:
                params['api_key'] = self.api_key
            
            url = f"{self.base_url}/efetch.fcgi"
            query_url = url + '?' + urllib.parse.urlencode(params)
            
            try:
                with urllib.request.urlopen(query_url) as response:
                    xml_data = response.read().decode()
                    batch_articles = self._parse_pubmed_xml(xml_data)
                    articles.extend(batch_articles)
                    
                    logger.info(f"Fetched batch {i//batch_size + 1}: {len(batch_articles)} articles")
            except Exception as e:
                logger.error(f"Fetch failed for batch: {e}")
            
            time.sleep(self.rate_limit)
        
        return articles
    
    def _parse_pubmed_xml(self, xml_data: str) -> List[Dict]:
        """Parse PubMed XML response"""
        articles = []
        
        try:
            root = ET.fromstring(xml_data)
            
            for article_elem in root.findall('.//PubmedArticle'):
                try:
                    # Extract PMID
                    pmid_elem = article_elem.find('.//PMID')
                    pmid = pmid_elem.text.strip() if pmid_elem is not None and pmid_elem.text else ''
                    
                    # Extract title (itertext handles inline formatting tags like <i>, <sup>)
                    title_elem = article_elem.find('.//ArticleTitle')
                    title = ''.join(title_elem.itertext()).strip() if title_elem is not None else ''
                    
                    # Extract abstract (preserve structured section labels like BACKGROUND/RESULTS)
                    abstract_parts = []
                    for abstract_elem in article_elem.findall('.//AbstractText'):
                        text = ''.join(abstract_elem.itertext()).strip()
                        if not text:
                            continue
                        label = abstract_elem.attrib.get('Label')
                        abstract_parts.append(f"{label}: {text}" if label else text)
                    abstract = ' '.join(abstract_parts)

                    # Extract authors
                    authors_list = []
                    for author_elem in article_elem.findall('.//AuthorList/Author'):
                        last = author_elem.findtext('LastName') or ''
                        initials = author_elem.findtext('Initials') or ''
                        collective = author_elem.findtext('CollectiveName') or ''
                        if last:
                            authors_list.append(f"{last} {initials}".strip())
                        elif collective:
                            authors_list.append(collective.strip())
                    authors = ', '.join(authors_list[:6])
                    if len(authors_list) > 6:
                        authors += ' et al.'

                    # Extract DOI
                    doi = ''
                    for id_elem in article_elem.findall('.//ArticleIdList/ArticleId'):
                        if id_elem.attrib.get('IdType') == 'doi' and id_elem.text:
                            doi = id_elem.text.strip()
                            break
                    
                    # Extract journal
                    journal_elem = article_elem.find('.//Journal/Title')
                    journal = journal_elem.text.strip() if journal_elem is not None and journal_elem.text else ''
                    
                    # Extract publication year
                    year_elem = article_elem.find('.//PubDate/Year')
                    if year_elem is None:
                        year_elem = article_elem.find('.//PubDate/MedlineDate')
                    year = year_elem.text.strip()[:4] if year_elem is not None and year_elem.text else ''
                    
                    # Extract MeSH keywords
                    keywords = []
                    for mesh_elem in article_elem.findall('.//MeshHeading/DescriptorName'):
                        if mesh_elem.text:
                            keywords.append(mesh_elem.text.strip())
                    
                    if title and abstract:
                        articles.append({
                            'pmid': pmid,
                            'doi': doi,
                            'title': title,
                            'abstract': abstract,
                            'authors': authors,
                            'journal': journal,
                            'year': int(year) if year.isdigit() else year,
                            'keywords': keywords,
                            'url': f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ''
                        })
                except Exception as e:
                    logger.warning(f"Failed to parse article: {e}")
                    continue
        except Exception as e:
            logger.error(f"XML parsing failed: {e}")
        
        return articles
    
    def download_medical_topics(
        self,
        topics: List[str],
        articles_per_topic: int = 50,
        output_filename: str = "pubmed_articles.json",
    ):
        """Download articles for multiple medical topics (deduplicated by PMID)"""
        logger.info(f"Downloading articles for {len(topics)} medical topics")
        
        all_articles = []
        seen_pmids = set()
        
        for topic in topics:
            logger.info(f"\nProcessing topic: {topic}")
            
            # Search for topic
            pmids = self.search(f"{topic}[Title/Abstract]", max_results=articles_per_topic)
            pmids = [p for p in pmids if p not in seen_pmids]
            
            if not pmids:
                continue
            
            # Fetch abstracts
            articles = self.fetch_abstracts(pmids)
            
            # Add topic tag and deduplicate
            for article in articles:
                pmid = article.get('pmid')
                if pmid and pmid in seen_pmids:
                    continue
                if pmid:
                    seen_pmids.add(pmid)
                article['topic'] = topic
                all_articles.append(article)
            
            time.sleep(self.rate_limit)
        
        # Save to JSON (merge with existing file if present)
        output_file = self.data_dir / output_filename
        if output_file.exists():
            try:
                existing = json.loads(output_file.read_text(encoding='utf-8'))
                existing_pmids = {a.get('pmid') for a in existing if a.get('pmid')}
                merged = list(existing) + [a for a in all_articles if a.get('pmid') not in existing_pmids]
                all_articles_to_save = merged
            except Exception:
                all_articles_to_save = all_articles
        else:
            all_articles_to_save = all_articles

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(all_articles_to_save, f, indent=2, ensure_ascii=False)
        
        logger.info(f"\n{'=' * 60}")
        logger.info(f"Downloaded {len(all_articles)} new articles (total saved: {len(all_articles_to_save)})")
        logger.info(f"Saved to: {output_file}")
        logger.info("=" * 60)
        
        return all_articles_to_save


def download_pubmed_for_medical_domains(email: str, api_key: Optional[str] = None):
    """Download PubMed articles for common medical domains"""
    
    api = PubMedAPI(email, api_key)
    
    # Medical topics to download
    medical_topics = [
        # Chronic diseases
        "diabetes mellitus treatment",
        "hypertension management",
        "cancer therapy",
        "asthma treatment",
        
        # Infectious diseases
        "pneumonia diagnosis",
        "influenza prevention",
        "antibiotic resistance",
        
        # Mental health
        "depression treatment",
        "anxiety disorders",
        
        # Common conditions
        "headache diagnosis",
        "back pain management",
        "arthritis treatment",
        
        # Preventive care
        "vaccination guidelines",
        "preventive screening",
        "health promotion"
    ]
    
    articles = api.download_medical_topics(medical_topics, articles_per_topic=30)
    
    return articles


def main():
    """Main entry point"""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Download PubMed abstracts with full citation metadata")
    parser.add_argument("--email", default=os.getenv("PUBMED_EMAIL"), help="NCBI contact email (or set PUBMED_EMAIL)")
    parser.add_argument("--api-key", default=os.getenv("PUBMED_API_KEY"), help="Optional NCBI API key")
    parser.add_argument("--topics", nargs="+", help="Custom list of medical topics to search")
    parser.add_argument("--max-results", type=int, default=30, help="Articles to fetch per topic (default: 30)")
    parser.add_argument("--output", default="pubmed_articles.json", help="Output filename inside data/pubmed/")
    args = parser.parse_args()

    print("=" * 60)
    print("PubMed Medical Literature Downloader")
    print("=" * 60)
    
    email = args.email
    if not email:
        print("\nNCBI requires an email address for API access.")
        email = input("Enter your email: ").strip()
    
    if not email:
        print("❌ No email provided. Exiting.")
        sys.exit(1)
    
    api_key = args.api_key
    try:
        if args.topics:
            api = PubMedAPI(email, api_key)
            articles = api.download_medical_topics(
                args.topics,
                articles_per_topic=args.max_results,
                output_filename=args.output,
            )
        else:
            articles = download_pubmed_for_medical_domains(email, api_key)
        
        print(f"\n✓ Total articles saved: {len(articles)}")
        print("\nNext steps:")
        print("1. Run: python scripts/build_vector_store.py --reset")
        print("2. Run: python scripts/build_knowledge_graph.py")
        
    except KeyboardInterrupt:
        print("\n\n⚠️  Download cancelled by user.")
    except Exception as e:
        logger.error(f"Download failed: {e}")
        raise


if __name__ == "__main__":
    main()
