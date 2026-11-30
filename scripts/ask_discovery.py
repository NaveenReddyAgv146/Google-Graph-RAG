"""Interactive Command-Line Interface for Discovery Copilot (GraphRAG).

Allows running questions against the Enterprise Knowledge Graph with full
Context Resolution, Query Planning, Hybrid Vector/GQL Retrieval,
Grounded Answer Synthesis, and Citation Validation.
"""

from dataclasses import dataclass
import os
import sys

_repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_common_src = os.path.join(_repo_root, "common", "src")
_discovery_src = os.path.join(_repo_root, "discovery-copilot")

sys.path.insert(0, _repo_root)
sys.path.insert(0, _discovery_src)
sys.path.insert(0, _common_src)

if os.path.exists("/home/naveen/.config/gcloud/application_default_credentials.json"):
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "/home/naveen/.config/gcloud/application_default_credentials.json"
os.environ["GOOGLE_CLOUD_PROJECT"] = "xenon-broker-513704-s9"
os.environ["ENABLE_LOCAL_TEST_AUTH"] = "true"

from app.planning.context_resolver import ContextResolver
from app.planning.conversation_memory import ConversationMemory
from app.planning.orchestrator import PlanOrchestrator
from app.planning.planner import QueryPlanner


@dataclass
class SimpleToolContext:
    user_id: str = "alex.chen@enterprise.com"


def ask_question(query: str, memory: ConversationMemory, session_history: list[dict[str, str]]) -> str:
    """Runs a single conversational turn through the Discovery Copilot pipeline."""
    # 1. Context Resolution (resolves pronouns & follow-ups)
    resolver = ContextResolver()
    resolved = resolver.resolve(
        query=query,
        memory=memory,
        session_history=session_history,
        max_turns=6,
    )

    if resolved.is_ambiguous and resolved.clarification_message:
        return resolved.clarification_message

    # 2. Query Planning
    planner = QueryPlanner()
    plan = planner.create_plan(
        query=resolved.resolved_query,
        session_context=session_history,
        resolved_customer=resolved.resolved_customer,
        resolved_card_id=resolved.resolved_card_id,
        resolved_technologies=resolved.resolved_technologies,
    )

    # 3. Plan Orchestration, Hybrid Retrieval, Synthesis & Validation
    tool_context = SimpleToolContext()
    orchestrator = PlanOrchestrator()
    validated_response = orchestrator.execute_plan_with_synthesis(plan, tool_context=tool_context)

    # 4. Update Memory
    if plan.extracted_entities:
        known_techs = [
            e.canonical_name for e in plan.extracted_entities
            if e.category.value == "technology" and e.is_canonical and e.canonical_name
        ]
        if known_techs:
            memory.add_active_technologies(known_techs)

    memory.update_from_validated_response(validated_response, intent=plan.intent)
    return validated_response.summary


def main():
    print("=" * 70)
    print("ENTERPRISE AGENTIC GRAPHRAG - DISCOVERY COPILOT CLI")
    print("=" * 70)
    print("Connected to Spanner Property Graph 'EnterpriseKnowledgeGraph'")
    print("Grounded citations and zero-hallucination policies are strictly enforced.")
    print("Type your question below (or 'exit' / 'quit' to end):\n")

    memory = ConversationMemory()
    session_history: list[dict[str, str]] = []

    # If query was passed via command line argument, run it directly
    if len(sys.argv) > 1:
        initial_query = " ".join(sys.argv[1:])
        print(f"User: {initial_query}\n")
        answer = ask_question(initial_query, memory, session_history)
        print(f"Copilot:\n{answer}\n")
        return

    # Interactive Loop
    while True:
        try:
            query = input("\nUser > ").strip()
            if not query:
                continue
            if query.lower() in ("exit", "quit", "q"):
                print("Exiting Discovery Copilot. Goodbye!")
                break

            print("\nSearching Spanner Property Graph & synthesizing verified answer...")
            answer = ask_question(query, memory, session_history)

            # Record turn
            session_history.append({"role": "user", "content": query})
            session_history.append({"role": "model", "content": answer})

            print(f"\nCopilot:\n{answer}\n")
            print("-" * 70)

        except KeyboardInterrupt:
            print("\nSession interrupted. Exiting.")
            break
        except Exception as exc:
            print(f"\n[Error]: {exc}")


if __name__ == "__main__":
    main()

