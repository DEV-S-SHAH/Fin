"""Company-agnostic due-diligence evaluation for the FinGraph answer path.

Modules (one concern each, none imports the engine except ``runner``):

* ``bank``     -- parse a question bank (sectioned markdown) into ``Question`` records
* ``runner``   -- ask every question through the engine, capture the raw payloads
* ``kinds``    -- classify what a question *asks for* (figure, trend, narrative, ...)
* ``graders``  -- extraction, display and fulfilment graders over a captured payload
* ``report``   -- aggregate grades into section scores, failure classes and focus areas

The harness never names a company: the bank file carries the issuer, and every
rule keys on the question's own words and the payload's own evidence.
"""
