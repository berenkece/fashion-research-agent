# Fashion Research Agent — Project Brief

## 1. Project Overview

**Project Name:** Fashion Research Agent  
**Project Type:** AI-powered Fashion Research & Intelligence System  
**MVP Development:** November 28–29, 2026

### Vision

Build an AI-powered research assistant that investigates fashion brands, creative directors, seasons, and collections.

The system should support historical and contemporary fashion research, visual references, collection comparisons, and structured research reports.

The initial demonstration will focus on Dior and its upcoming Pre-Fall 2027 show (Trinity College Dublin, 4 December 2026 — i.e. after the MVP weekend), but the architecture must remain brand-independent.

> **Note:** Final implementation decisions live in `docs/DECISIONS.md`. Where this brief and DECISIONS.md differ, DECISIONS.md wins.

## 2. Core Features

### 2.1 Flexible Research Queries

Users can search using natural language or structured filters.

Supported dimensions:

- Brand
- Creative Director
- Season
- Year
- Collection / Fashion Show

The system must support:

**Single dimension**
- Dior
- Jonathan Anderson
- Fall/Winter 2025

**Two dimensions**
- Dior + Fall/Winter 2025
- Jonathan Anderson + Loewe
- Dior + John Galliano

**Three dimensions**
- Dior + John Galliano + Fall/Winter 2007
- Loewe + Jonathan Anderson + Spring/Summer 2024

**General research**
- Major luxury fashion trends this season
- Evolution of contemporary couture
- Changes in creative direction across luxury fashion houses

Users should not be required to fill every filter. Natural-language queries must be supported.

### 2.2 Historical and Contemporary Archive

The system must support both current and historical collections.

Important considerations:
- Creative directors may work for multiple brands.
- A brand may have multiple creative directors across different periods.
- Creative director appointments must be associated with historical date ranges.
- Collection season and actual show date are separate attributes.
- Historical information must be verified using reliable sources.

### 2.3 Visual Research

Include relevant collection and runway image references.

For each image:
- Image URL
- Original source URL
- Caption
- Associated collection
- Source attribution

Do not invent image URLs or claim an image belongs to a collection without verification.

The initial MVP collects and displays visual references. Advanced image understanding is a future feature.

### 2.4 Collection Comparison

Users can compare:
- Different seasons of the same brand
- Different creative directors at the same brand
- The same creative director across different brands
- Different collections from different periods

Example:

Compare John Galliano's Dior era with Jonathan Anderson's Dior era.

Comparison dimensions:
- Creative direction
- Design philosophy
- Silhouette
- Color palette
- Fabrics and textures
- Craftsmanship
- Inspirations and themes
- Historical context

## 3. Research Report Structure

Every research report should contain:

1. **Collection Overview**
   - Brand
   - Creative director
   - Season
   - Year
   - Show date
   - Collection context

2. **Historical Context**
   - Brand history relevant to the collection
   - Creative director's tenure
   - Fashion industry context

3. **Creative Direction**
   - Design philosophy
   - Inspirations
   - Main concepts

4. **Design Language**
   - Silhouettes
   - Fabrics
   - Colors
   - Textures
   - Patterns
   - Craftsmanship

5. **Visual Research**
   - Runway references
   - Collection images
   - Captions and source links

6. **Critical Analysis**
   - Fashion significance
   - Distinctive design choices
   - Interpretation and commentary

7. **Comparison**
   - Included only when requested.

8. **References**
   - Source title
   - Publisher
   - URL
   - Publication date when available

Clearly distinguish verified facts from AI-generated interpretation.

## 4. Technical Stack

| Component | Technology |
|---|---|
| Programming Language | Python |
| Agent Orchestration | LangGraph |
| LLM | OpenAI API |
| Web Research | Search API abstraction |
| Data Validation | Pydantic |
| User Interface | Streamlit |
| Initial Storage | JSON / SQLite |
| Version Control | Git & GitHub |

Keep the search provider modular so it can be replaced without changing the research workflow.

Avoid unnecessary infrastructure in the MVP. PostgreSQL, Neo4j, vector databases, and advanced computer vision are not initial requirements.

## 5. System Architecture

### Workflow

1. User submits a research query.
2. Query Parser extracts structured parameters.
3. Research Planner determines the required research tasks.
4. Web Research collects relevant information and sources.
5. Evidence Validator checks factual consistency and source quality.
6. Fashion Analysis interprets the collected information.
7. Comparison module runs when multiple collections are requested.
8. Report Generator produces the final report.
9. Streamlit displays the report, images, and references.

### LangGraph Nodes

- query_parser
- research_planner
- web_research
- evidence_validator
- fashion_analysis
- collection_comparison
- report_generator

Use conditional edges for optional comparison and additional research.

### Shared State

The LangGraph State should hold:
- Original user query
- Parsed query
- Brand and creative director information
- Season and year
- Research plan
- Search results
- Sources
- Image references
- Validated evidence
- Fashion analysis
- Comparison results
- Final report
- Error and retry information

Start with a controlled workflow rather than multiple independent, uncontrolled agents.

## 6. Data Model

### Brand
- brand_id
- name
- country

### CreativeDirector
- director_id
- name
- biography

### BrandTenure
- brand_id
- director_id
- start_date
- end_date

This entity is essential for correctly representing historical creative-director relationships.

### Collection
- collection_id
- brand_id
- director_id
- collection_name
- season
- year
- show_date

### Source
- source_id
- collection_id
- title
- publisher
- url
- publication_date
- source_type

### ImageReference
- image_id
- collection_id
- image_url
- source_url
- caption

Use Pydantic models to validate structured outputs.

## 7. Suggested Project Structure

```text
fashion-research-agent/
│
├── app.py
├── requirements.txt
├── .env.example
├── README.md
│
├── src/
│   ├── agents/
│   │   ├── query_parser.py
│   │   ├── research_planner.py
│   │   ├── researcher.py
│   │   ├── validator.py
│   │   ├── fashion_analyst.py
│   │   └── report_generator.py
│   │
│   ├── graph/
│   │   ├── state.py
│   │   └── workflow.py
│   │
│   ├── tools/
│   │   ├── web_search.py
│   │   └── image_search.py
│   │
│   ├── models/
│   │   ├── query.py
│   │   ├── collection.py
│   │   └── report.py
│   │
│   └── utils/
│       └── source_utils.py
│
├── data/
│   └── collections.json
│
└── tests/
    ├── test_query_parser.py
    ├── test_validation.py
    └── test_comparison.py
```

Create modules incrementally. Do not create unnecessary empty files before their implementation is needed.

## 8. Weekend Development Plan

### Saturday — Core Research System

- Set up Python environment and GitHub repository.
- Define Pydantic models.
- Implement Query Parser.
- Create LangGraph State and workflow.
- Integrate web search.
- Collect and validate sources.
- Test basic research queries.

**Saturday goal:** A working research workflow that understands queries and collects source-backed information.

### Sunday — Fashion Intelligence and UI

- Implement Fashion Analysis.
- Implement Collection Comparison.
- Integrate image references.
- Implement Report Generator.
- Build Streamlit interface.
- Test different query combinations.
- Prepare README and GitHub documentation.

**Sunday goal:** A usable MVP with research, analysis, comparison, visual references, and reports.

## 9. Acceptance Criteria

The MVP should successfully handle:

| Test | Query | Expected Output |
|---|---|---|
| 1 | Dior Fall/Winter 2007 | Single collection report |
| 2 | Jonathan Anderson at Loewe | Brand and creative-director research |
| 3 | Dior + John Galliano + Fall/Winter 2007 | Historically grounded research |
| 4 | Galliano Dior vs. Anderson Dior | Collection/period comparison |
| 5 | Luxury fashion trends this season | General research report |

Additional requirements:
- Correctly extract query dimensions.
- Avoid mixing different creative-director periods.
- Cite important factual claims.
- Identify missing or conflicting information.
- Include verified image references.
- Clearly distinguish facts from interpretation.
- Handle failed searches and incomplete results gracefully.

## 10. MVP Non-Goals

Do not implement these in the first weekend:

- Advanced computer vision
- Automatic garment segmentation
- Silhouette detection
- Fabric classification
- Image similarity search
- Large-scale fashion knowledge graph
- Full historical fashion database
- Complex multi-agent orchestration

Keep the architecture extensible for these future additions.

## 11. Future Roadmap

### Phase 2 — Fashion Visual Intelligence
- Image-based collection analysis
- Silhouette detection
- Color palette extraction
- Fabric and texture classification
- Similarity analysis between collections

### Phase 3 — Fashion Knowledge Graph
- Brand–creative director relationships
- Historical collection relationships
- Design inspiration connections
- Fashion timeline exploration

### Phase 4 — Advanced Research
- Trend analysis across seasons
- Cross-brand comparisons
- Creative-director style evolution
- Fashion industry intelligence dashboard

## 12. Development Principles

1. Build incrementally.
2. Keep components modular.
3. Use structured outputs wherever possible.
4. Never fabricate sources, dates, images, or historical relationships.
5. Validate important facts before generating reports.
6. Keep research and fashion interpretation separate.
7. Write tests for query parsing and historical relationships.
8. Keep API keys in environment variables.
9. Never commit `.env` or API credentials.
10. Document implementation decisions in README.

## 13. First Development Task

Start by designing the Pydantic data models and the structured query schema.

Before implementing the entire application:
1. Define the query schema.
2. Define the collection and historical relationship models.
3. Test whether the schema supports all query combinations.
4. Then implement the LangGraph workflow.

The objective is to create a modular, reliable Fashion Research Agent that can eventually evolve into a Fashion Intelligence platform.