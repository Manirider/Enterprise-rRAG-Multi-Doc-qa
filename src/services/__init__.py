"""Application services (use-case layer).

Each sub-package is one bounded capability of the platform:

* ``ingestion``  - upload -> parse -> chunk -> embed -> persist pipeline
* ``chunking``   - text splitting strategies (fixed / recursive / semantic)
* ``embeddings`` - batched, retrying embedding client
* ``llm``        - chat completions, streaming, prompt templates
* ``retrieval``  - dense search + hybrid fusion + reranking + thresholding
* ``citation``   - context assembly, citation extraction/validation, grounding
* ``query``      - the conversational QA use case (history, rewrite, answer)
"""
