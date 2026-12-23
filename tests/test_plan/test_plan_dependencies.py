from unittest.mock import patch, sentinel

import pytest

from sceptre.config.graph import StackGraph
from sceptre.context import SceptreContext
from sceptre.plan.plan import SceptrePlan
from sceptre.stack import Stack


def make_stack(name, dependencies=()):
    return Stack(
        name=name,
        project_code="project",
        region="region",
        template_handler_config={"path": "template.yaml"},
        dependencies=list(dependencies),
    )


class TestDependencies:
    """The stacks depend on each other in a line: vpc <- ecs <- service. The bucket is unrelated."""

    def setup_method(self, method):
        self.vpc = make_stack("dev/vpc")
        self.ecs = make_stack("dev/ecs", [self.vpc])
        self.service = make_stack("dev/service", [self.ecs])
        self.bucket = make_stack("dev/bucket")
        self.stacks = {self.vpc, self.ecs, self.service, self.bucket}

    def _plan(self, **context):
        with patch("sceptre.plan.plan.ConfigReader") as reader:
            reader.return_value.construct_stacks.return_value = (
                self.stacks,
                self.stacks,
            )
            return SceptrePlan(
                SceptreContext(project_path="project", command_path="dev", **context)
            )

    def test_dependencies_among_all_stacks(self):
        assert StackGraph(self.stacks).dependencies_among(self.stacks) == {
            self.vpc: set(),
            self.ecs: {self.vpc},
            self.service: {self.ecs},
            self.bucket: set(),
        }

    def test_dependencies_among_keeps_the_order_across_a_removed_stack(self):
        remaining = {self.vpc, self.service, self.bucket}

        assert StackGraph(self.stacks).dependencies_among(remaining) == {
            self.vpc: set(),
            self.service: {self.vpc},
            self.bucket: set(),
        }

    @pytest.mark.parametrize("command", ["launch", "delete"])
    @patch("sceptre.plan.plan.SceptrePlanExecutor")
    def test_plan_gives_the_executor_the_dependencies(self, executor, command):
        executor.return_value.execute.return_value = sentinel.responses
        plan = self._plan()

        assert getattr(plan, command)() is sentinel.responses

        assert (
            executor.call_args.kwargs["dependencies"]
            == {
                "launch": {
                    self.vpc: set(),
                    self.ecs: {self.vpc},
                    self.service: {self.ecs},
                    self.bucket: set(),
                },
                "delete": {
                    self.vpc: {self.ecs},
                    self.ecs: {self.service},
                    self.service: set(),
                    self.bucket: set(),
                },
            }[command]
        )

    @patch("sceptre.plan.plan.SceptrePlanExecutor")
    def test_plan_keeps_the_order_across_a_stack_removed_from_the_plan(self, executor):
        plan = self._plan()
        plan.resolve("launch")
        plan.remove_stack_from_plan(self.ecs)

        plan.launch()

        assert executor.call_args.kwargs["dependencies"] == {
            self.vpc: set(),
            self.service: {self.vpc},
            self.bucket: set(),
        }

    @patch("sceptre.plan.plan.SceptrePlanExecutor")
    def test_plan_gives_no_dependencies_when_they_are_ignored(self, executor):
        self._plan(ignore_dependencies=True).launch()

        assert executor.call_args.kwargs["dependencies"] == {}
