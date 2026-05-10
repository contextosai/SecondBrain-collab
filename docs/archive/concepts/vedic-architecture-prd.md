# SecondBrain Vedic Architecture PRD

The Vedas and Rigvedic tradition do not describe the brain as an anatomical organ the way modern neuroscience does. They describe a functional architecture of mind: how perception, thought, memory, identity, intention, action, and consciousness relate. In the Aitareya Upanishad of the Rigvedic corpus, knowledge/consciousness is treated as foundational; the Vedic Heritage Portal summarizes it as "the world is led by Knowledge... Knowledge is Brahman." Rigveda 1.89.1 asks that beneficial impulses come from every direction, and Rigveda 10.191 emphasizes shared mind, common resolve, and coordinated action. Vedmandir's interpretation adds a practical model: mana/manas receives information from the organs, buddhi decides, ahankar gives the I-sense, and chitta holds impressions/effects.

So, if you want to make SecondBrain work more like a human brain, do not build it as one giant note store or one giant embedding index. Build it as an Antahkarana Stack.

## 1) Vedic-inspired model of how the "brain" works

### 1. Perception first

The outer organs gather signals; the inner system does not think in a vacuum. In Indian psychological descriptions, manas works with the organs of knowledge and action, coordinating input and response. Vedmandir also explicitly says manas gathers information from the organs and passes it to buddhi.

**SecondBrain equivalent:** connectors, sensors, ingestion, event streams, OCR/ASR, email/calendar/files, browser capture, voice notes, meeting transcripts.

### 2. Manas = attention + routing + oscillation

Manas is not final judgment. It is the traffic controller: it notices, compares, alternates, considers options, and keeps switching among inputs and possibilities. Dharmawiki describes manas as the faculty of sankalpa-vikalpa -- forming and wavering among alternatives -- and as the place where information gathering happens.

**SecondBrain equivalent:**

- attention router
- salience scoring
- interrupt handling
- working context selection
- "what should I focus on now?" engine

### 3. Buddhi = discrimination and decision

Buddhi is the faculty of nishchaya -- determination, discrimination, deciding what is true, useful, right, or next. Vedmandir distinguishes it from manas, and Dharmawiki frames it as the decision faculty.

**SecondBrain equivalent:**

- planner
- evaluator/judge
- policy engine
- reasoning engine
- trade-off engine
- truth/confidence layer

### 4. Chitta = memory substrate + impressions

Vedmandir describes chitta as the place where incoming information is contained and from which related thoughts/actions arise; it also says the effects of karma/deeds are inserted into chitta. Classical summaries also describe chitta as the storehouse of samskaras/vasanas and recollection.

**SecondBrain equivalent:**

- long-term memory
- episodic memory
- semantic memory
- procedural memory
- emotional/importance weighting
- habit traces
- pattern priors
- experience replay

### 5. Ahamkara = identity and ownership

Ahamkara is not just "bad ego"; it is the I-maker -- the system that says "this is about me, my role, my goals, my preferences, my boundaries." Vedmandir and standard antahkarana descriptions both include ahamkara as a core inner faculty.

**SecondBrain equivalent:**

- user identity graph
- preferences
- stable values
- role-based self-model
- ownership of goals/projects
- "this matters to the user because..." layer

### 6. Prana = activation and execution energy

Vedmandir links the subtle functioning of mind with organs and the five pranas in the sukshma sharira. Even if you do not take that metaphysically, it maps well to the idea that cognition needs an activation substrate -- timing, rhythm, energy, and execution capacity.

**SecondBrain equivalent:**

- runtime orchestration
- scheduling
- compute budget allocation
- notification cadence
- background jobs
- wake/sleep cycles
- urgency and energy management

### 7. Consciousness is not the same as memory

The Aitareya material centers knowledge/consciousness at a deeper level than mere stored content. That means the system should not confuse "having many notes" with "being intelligent."

**SecondBrain equivalent:**

- a witness layer / meta-cognition layer
- self-monitoring
- uncertainty awareness
- reflection over its own outputs

## 2) What should be added inside SecondBrain

This is the concrete module list to add.

### A. Indriya Layer -- sensory system

Add a first-class Perception Layer:

- inbox/email reader
- calendar reader
- browser/web clipper
- local file watcher
- PDF/image/audio/video ingestion
- voice memo capture
- meeting transcript ingestion
- location/time/device context
- API/event connectors

This gives SecondBrain its eyes, ears, and touchpoints. Rigvedic thought values receiving useful impulses from all directions; your system should therefore be natively multi-source, not repo-centric.

### B. Manas Layer -- attention router

Add a dedicated Attention OS:

- salience scoring
- novelty detection
- interruption queue
- context window assembly
- current-focus object
- competing-thought queue
- active thread switching
- short-horizon working memory

Without this, SecondBrain becomes a storage engine, not a mind.

### C. Buddhi Layer -- reason + decide

Add a strong Buddhi Engine:

- planner
- evaluator
- verifier
- contradiction detector
- decision memo generator
- what-changed analyzer
- cost/benefit engine
- "best next action" selector

This should be separate from retrieval. Retrieval fetches. Buddhi decides.

### D. Chitta Layer -- memory beyond embeddings

Do not store everything as vector chunks only. Chitta-like memory should contain:

- episodic memory: what happened, when, with whom
- semantic memory: concepts, definitions, frameworks
- procedural memory: how to do recurring tasks
- preference memory: likes, dislikes, defaults
- value memory: principles, non-negotiables
- emotional/importance tags
- unresolved tensions and open loops
- compressed summaries
- raw traces for auditability
- forgetting/decay rules
- reconsolidation after reuse

Vedmandir's framing of chitta as impression-bearing and classical sources treating it as recollection/storehouse make this the closest Vedic analogue to a real memory architecture.

### E. Ahamkara Layer -- self model

Add a Self Model Service:

- identity profile
- roles and hats
- current life themes
- long-term ambitions
- project ownership map
- taste/style profile
- personal constraints
- social graph and relationship strength
- "how I usually decide" patterns

This is what prevents generic outputs. It makes the system yours.

### F. Sankalpa Layer -- intention and resolve

Manas vacillates; Sankalpa stabilizes. Add:

- goal registry
- mission hierarchy
- intent formation
- commitment tracker
- streaks/habits
- review cadence
- priority arbitration

This is the bridge from thought to directed becoming.

### G. Karma/Samskara Layer -- learning from actions

Vedmandir's emphasis on effects being inserted into chitta is a very useful design cue: every action should leave a structured residue.

Add:

- action log
- outcome log
- success/failure labeling
- regret markers
- postmortem memory
- reward model
- habit learning
- bias detection
- "don't repeat this mistake" memory

This becomes your experience-shaped intelligence.

### H. Viveka/Dharma Layer -- ethics and guardrails

Buddhi without viveka becomes clever but unsafe.

Add:

- policy and privacy guardrails
- truthfulness checks
- source reliability scoring
- user-consent boundaries
- reputational risk checks
- long-term consequence evaluator
- "should I do this?" gate before "can I do this?"

### I. Prana Layer -- runtime vitality

Add a Cognitive Runtime Manager:

- wake/sleep modes
- active vs passive monitoring
- urgency routing
- compute budget throttling
- task energy estimation
- reminder timing
- execution heartbeat
- overload protection

This is the operational equivalent of prana.

### J. Dhyana Layer -- focus mode

Human brains are not only reactive; they can enter sustained depth. Add:

- distraction-free deep-work sessions
- single-thread mode
- bounded context lock
- silent reflection windows
- uninterrupted synthesis mode
- long-form reasoning sessions

That is how SecondBrain stops being merely chatty and becomes contemplative.

### K. Shravana-Manana-Nididhyasana loop

This is one of the most powerful Vedic-inspired upgrades.

Map it as:

- **Shravana** = capture and ingest
- **Manana** = reflect, question, compare, reason
- **Nididhyasana** = internalize into stable models, habits, and decisions

So every important input should pass through:

1. capture
2. structured reflection
3. synthesis
4. memory consolidation
5. behavior update

This turns information into wisdom.

### L. Sabha Layer -- multi-agent consensus

Rigveda 10.191 is extremely relevant for agent systems: come together, speak together, align minds, align resolve.

So add:

- planner agent
- critic agent
- historian agent
- memory curator
- ethics/guardrails agent
- execution agent
- consensus protocol
- dissent logging

This gives you a society of mind, not a monolith.

## 3) The final architecture in one line

SecondBrain should be built as:

**Perception -> Attention -> Working Memory -> Reasoning -> Identity -> Long-term Memory -> Action -> Reflection -> Reconsolidation**

And the Vedic labels map roughly as:

| Vedic Concept | System Layer |
|---|---|
| Indriyas | Perception interfaces |
| Manas | Attention + routing + working context |
| Buddhi | Reasoning + judgment + planning |
| Chitta | Long-term memory + impressions + recall substrate |
| Ahamkara | Self model + ownership + preferences |
| Prana | Runtime activation + energy + execution |
| Atman/Witness | Meta-awareness, reflection, oversight |

This mapping is an architectural synthesis, not a literal claim that Vedic texts describe software modules or modern neuroanatomy. It is the most faithful way to convert the tradition into system design.

## 4) The most important practical takeaway

If you only add one thing, add this:

**Do not make SecondBrain "better notes." Make it a living loop of attention, judgment, identity, memory, and reflection.**

That means the highest-priority missing pieces are:

1. Attention router
2. Self model
3. Multi-store memory
4. Evaluator/Buddhi engine
5. Reflection + reconsolidation loop
6. Action-outcome learning ledger

That is what will make it feel less like a database and more like a mind.
