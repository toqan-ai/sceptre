from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest

from sceptre.plan.executor import SceptrePlanExecutor
from sceptre.stack import Stack


class TestSceptrePlanExecutor:
    def setup_method(self, method):
        # Create mock stacks
        self.stack1 = Mock(spec=Stack)
        self.stack1.name = "stack1"
        self.stack2 = Mock(spec=Stack)
        self.stack2.name = "stack2"
        self.stack3 = Mock(spec=Stack)
        self.stack3.name = "stack3"

        # Common test data
        self.command = "launch"

    def test_max_concurrency_none_uses_natural_limit(self):
        """Test that when max_concurrency is None, natural concurrency is used"""
        launch_order = [{self.stack1, self.stack2, self.stack3}]  # 3 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=None)

        assert executor.num_threads == 3

    def test_max_concurrency_limits_threads(self):
        """Test that max_concurrency limits the number of threads"""
        launch_order = [{self.stack1, self.stack2, self.stack3}]  # 3 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=2)

        assert executor.num_threads == 2

    def test_max_concurrency_larger_than_batch_size_uses_natural_limit(self):
        """Test that max_concurrency larger than batch size uses natural limit"""
        launch_order = [{self.stack1, self.stack2}]  # 2 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=5)

        assert executor.num_threads == 2

    def test_max_concurrency_one_sequential_execution(self):
        """Test that max_concurrency=1 forces sequential execution"""
        launch_order = [{self.stack1, self.stack2, self.stack3}]  # 3 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=1)

        assert executor.num_threads == 1

    def test_empty_launch_order_uses_one_thread(self):
        """Test that empty launch order defaults to 1 thread"""
        launch_order = [set()]  # Empty batch

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=None)

        assert executor.num_threads == 1

    def test_empty_launch_order_with_max_concurrency(self):
        """Test that empty launch order with max_concurrency still defaults to 1 thread"""
        launch_order = [set()]  # Empty batch

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=5)

        assert executor.num_threads == 1

    def test_multiple_batches_uses_largest_batch_size(self):
        """Test that thread count is based on the largest batch"""
        launch_order = [
            {self.stack1},  # 1 stack
            {self.stack2, self.stack3},  # 2 stacks (largest batch)
        ]

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=None)

        assert executor.num_threads == 2

    def test_multiple_batches_with_max_concurrency(self):
        """Test max_concurrency applies to largest batch across multiple batches"""
        launch_order = [
            {self.stack1},  # 1 stack
            {self.stack2, self.stack3},  # 2 stacks (largest batch)
        ]

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=1)

        assert executor.num_threads == 1

    @patch("sceptre.plan.executor.ThreadPoolExecutor")
    def test_execute_uses_correct_max_workers(self, mock_thread_pool):
        """Test that execute() uses the calculated num_threads as max_workers"""
        launch_order = [{self.stack1, self.stack2}]
        max_concurrency = 1

        mock_thread_pool.side_effect = ThreadPoolExecutor

        with patch("sceptre.plan.executor.StackActions"):
            executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency)
            executor.execute()

        # Verify ThreadPoolExecutor was called with correct max_workers
        mock_thread_pool.assert_called_once_with(max_workers=1)

    def test_zero_max_concurrency_treated_as_none(self):
        """Test that max_concurrency=0 is treated as no limit (natural concurrency)"""
        launch_order = [{self.stack1, self.stack2, self.stack3}]  # 3 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=0)

        # Should use natural concurrency (3) since 0 is treated as "no limit"
        assert executor.num_threads == 3

    def test_negative_max_concurrency_treated_as_none(self):
        """Test that negative max_concurrency is treated as no limit (natural concurrency)"""
        launch_order = [{self.stack1, self.stack2, self.stack3}]  # 3 stacks in parallel

        executor = SceptrePlanExecutor(self.command, launch_order, max_concurrency=-1)

        # Should use natural concurrency (3) since negative is treated as "no limit"
        assert executor.num_threads == 3


class TestSceptrePlanExecutorOrder:
    """Tests of the order in which execute() starts the stacks"""

    TIMEOUT = 5

    def setup_method(self, method):
        self.vpc, self.ecs, self.bucket, self.service = (
            self._stack(name) for name in ("vpc", "ecs", "bucket", "service")
        )
        self.actions = {}
        self.started = []
        self.finished = []
        self.patcher = patch(
            "sceptre.plan.executor.StackActions", side_effect=self._stack_actions
        )
        self.patcher.start()

    def teardown_method(self, method):
        self.patcher.stop()

    def _stack(self, name):
        stack = Mock(spec=Stack)
        stack.name = name
        return stack

    def _stack_actions(self, stack):
        def launch():
            self.started.append(stack)
            result = self.actions.get(stack, lambda: "complete")()
            self.finished.append(stack)
            return result

        return Mock(launch=launch)

    def _execute(self, launch_order, dependencies=None, max_concurrency=None):
        return SceptrePlanExecutor(
            "launch", launch_order, max_concurrency, dependencies
        ).execute()

    def test_stack_does_not_wait_for_unrelated_stack_of_earlier_batch(self):
        service_finished = Event()
        waits = []

        def slow_bucket():
            waits.append(service_finished.wait(self.TIMEOUT))
            return "complete"

        def service():
            service_finished.set()
            return "complete"

        self.actions = {self.bucket: slow_bucket, self.service: service}

        responses = self._execute(
            [{self.vpc, self.bucket}, {self.service}],
            {self.service: {self.vpc}},
        )

        assert waits == [True]
        assert self.finished[-1] is self.bucket
        assert responses == {
            self.vpc: "complete",
            self.bucket: "complete",
            self.service: "complete",
        }

    def test_stack_waits_for_each_of_its_dependencies(self):
        checks = []

        def service():
            checks.append({self.vpc, self.ecs} <= set(self.finished))
            return "complete"

        self.actions = {self.service: service}

        self._execute(
            [{self.vpc}, {self.ecs}, {self.service}],
            {self.ecs: {self.vpc}, self.service: {self.vpc, self.ecs}},
        )

        assert checks == [True]
        assert self.started == [self.vpc, self.ecs, self.service]

    def test_dependents_of_failed_stack_still_start(self):
        self.actions = {self.vpc: lambda: "failed"}

        responses = self._execute([{self.vpc}, {self.ecs}], {self.ecs: {self.vpc}})

        assert responses == {self.vpc: "failed", self.ecs: "complete"}

    def test_error_stops_new_stacks_and_lets_running_stacks_finish(self):
        vpc_raises = Event()

        def vpc():
            vpc_raises.set()
            raise RuntimeError("vpc")

        def bucket():
            vpc_raises.wait(self.TIMEOUT)
            return "complete"

        self.actions = {self.vpc: vpc, self.bucket: bucket}

        with pytest.raises(RuntimeError, match="vpc"):
            self._execute(
                [{self.vpc, self.bucket}, {self.ecs}, {self.service}],
                {self.ecs: {self.vpc}, self.service: {self.ecs}},
            )

        assert self.finished == [self.bucket]
        assert self.ecs not in self.started
        assert self.service not in self.started

    def test_error_stops_ready_stacks_that_wait_for_a_thread(self):
        def raise_error():
            raise RuntimeError("error")

        stacks = {self.vpc, self.ecs, self.bucket, self.service}
        self.actions = {stack: raise_error for stack in stacks}

        with pytest.raises(RuntimeError, match="error"):
            self._execute([stacks], {}, max_concurrency=1)

        assert len(self.started) == 1

    def test_without_dependencies_each_batch_waits_for_earlier_batches(self):
        checks = []

        def service():
            checks.append({self.vpc, self.bucket} <= set(self.finished))
            return "complete"

        self.actions = {self.service: service}

        self._execute([{self.vpc, self.bucket}, {self.service}])

        assert checks == [True]

    def test_dependency_outside_the_launch_order_is_ignored(self):
        responses = self._execute([{self.service}], {self.service: {self.vpc}})

        assert responses == {self.service: "complete"}

    def test_max_concurrency_one_completes_all_stacks(self):
        responses = self._execute(
            [{self.vpc, self.bucket}, {self.ecs}, {self.service}],
            {self.ecs: {self.vpc}, self.service: {self.ecs, self.bucket}},
            max_concurrency=1,
        )

        assert set(responses) == {self.vpc, self.bucket, self.ecs, self.service}
        assert self.started[-1] is self.service

    def test_empty_launch_order(self):
        assert self._execute([set()], {}) == {}
