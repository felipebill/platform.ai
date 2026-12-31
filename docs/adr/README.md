# Architecture decision records

Short records of decisions that are costly to reverse: the context, the choice and its consequences. An accepted record is not rewritten; a new one supersedes it.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-llm-gateway-with-litellm.md) | Use an LLM gateway, with LiteLLM | Accepted |
| [0002](0002-agent-identity-with-a-github-app.md) | Give the agent its own identity with a GitHub App | Accepted |
| [0003](0003-agent-loop-and-definitions.md) | Run agents with LangChain and define them in our own YAML | Accepted |
| [0004](0004-orchestration-with-langgraph.md) | Orchestrate the agents with LangGraph | Accepted |
| [0005](0005-events-with-kafka-redis-and-postgres.md) | Start the agents with events, using Kafka, Redis and Postgres | Accepted |
| [0007](0007-local-ui-with-vue.md) | Build the local UI with Vue, on top of a small API | Accepted |
| [0008](0008-pipelines-in-a-file.md) | Describe a pipeline in a file, as a list of steps between fixed ones | Accepted |
