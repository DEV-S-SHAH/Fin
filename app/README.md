# The rebuilt platform (in progress)

One PostgreSQL database holds text, vectors and the graph. No Docker, and no daily update job.
The current web app (`ui/`, `sandbox_engine/`) does not use this code yet.

## Install and use

```bash
pip install -r app/requirements.txt
echo "SEC_USER_AGENT=YourAppName you@example.com" >> .env   # SEC requires a contact
python -m app setup                      # creates the database in ~/.finrag, downloads the model
python -m app ask TSLA "How many board meetings were held?"
python -m app add TSLA ~/Documents/minutes.pdf              # your own files: pdf, docx, txt, md, html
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

## What it cannot do

Companies do not publish internal meetings. Only SEC filings and files you add are searched.
Added files stay in your database. If they hold non-public information about a listed company,
trading on it may be illegal.

## Not yet

Written answers, reported figures (XBRL), router beyond the two topics, reranker, 8-K exhibits,
graph links from your own documents, web UI. LadybugDB is removed once this has been tested and
the web app uses it.
