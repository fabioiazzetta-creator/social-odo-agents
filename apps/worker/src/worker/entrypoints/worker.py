"""Worker entrypoint: discovers every workflow in worker.workflows and runs the worker."""

import asyncio

import mistralai.workflows as workflows

import worker.workflows  # noqa: F401  (importing registers the workflows)


async def main() -> None:
    workflow_classes = workflows.discover_all_workflows_in_package("worker.workflows")
    client = workflows.WorkflowsClient()
    await client.run_worker(workflow_classes)


if __name__ == "__main__":
    asyncio.run(main())
