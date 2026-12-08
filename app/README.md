# The rebuilt platform (in progress)

One PostgreSQL database holds text, vectors and the graph. No Docker, and no daily update job.
The current web app (`ui/`, `sandbox_engine/`) does not use this code yet.

## Install and use

```bash
pip install -r app/requirements.txt
echo "SEC_USER_AGENT=YourAppName you@example.com" >> .env   # SEC requires a contact
python -m app setup                      # creates the database in ~/.finrag, downloads the models
python -m app ask TSLA "How many board meetings were held?"
python -m app find TSLA "impact report"                     # find openly published PDFs and store them
python -m app ask TSLA "What are the emissions goals?" --find
python -m app add TSLA ~/Documents/minutes.pdf              # your own files, or an https link to a PDF
python -m app ingest                                        # the filings saved in this repo
```

To use a hosted PostgreSQL (with `pgvector`) instead, set `FINRAG_DSN`.

## How a question is handled

1. The ticker is matched to its SEC identity (CIK).
2. If that company and topic were not checked in the last day, the needed filings are fetched.
   Board and governance questions read proxy statements (DEF 14A) and director-related 8-Ks, and
   build the graph from Forms 3, 4 and 5. Other questions read the 10-K, 10-Q and 8-K.
3. Keyword and meaning search run within that one company.
4. Answers are quoted passages with sources. Your own documents are labelled `EXTERNAL`.

The first question about a company downloads and indexes filings, so it takes far longer than
later ones.

## Finding PDFs

Three places are searched at once, then up to six new PDFs are downloaded in parallel:

- SEC annual reports to shareholders (form ARS).
- The company's website, found through Wikidata, within two clicks of the home page. Sites that
  forbid or block programs yield nothing.
- Web search through [Tavily](https://tavily.com), only if `TAVILY_API_KEY` is set in `.env`. The
  company name and topic are sent to it.

A PDF from search or another host must name the company in its first pages. Web PDFs are labelled
`EXTERNAL` and cited by page. They remain their publishers' copyright: keep them for your own
research.

PDFs are parsed by [LiteParse](https://github.com/run-llama/liteparse) (Apache-2.0), with
[OCRia-nano-1](https://huggingface.co/llamaindex/OCRia-nano-1) for scanned pages. **The OCR model
has its own licence:** reported as free for personal and research use and for organisations under
$2M revenue and funding, with a paid licence needed above that or for a product competing with
LlamaIndex's parsing service. Read it before any commercial launch.

## What it cannot do

Companies do not publish internal meetings. Only SEC filings and files you add are searched.
Added files stay in your database. If they hold non-public information about a listed company,
trading on it may be illegal.

## Not yet

Written answers, reported figures (XBRL), router beyond the two topics, reranker, 8-K exhibits,
graph links from your own documents, web UI. LadybugDB is removed once this has been tested and
the web app uses it.
