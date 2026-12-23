# -*- coding: utf-8 -*-

"""
sceptre.plan.executor

This module implements a SceptrePlanExecutor, which is responsible for
executing the command specified in a SceptrePlan.
"""

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Dict, List, Set, Optional

from sceptre.plan.actions import StackActions
from sceptre.stack import Stack


class SceptrePlanExecutor(object):
    def __init__(
        self,
        command: str,
        launch_order: List[Set[Stack]],
        max_concurrency: Optional[int],
        dependencies: Optional[Dict[Stack, Set[Stack]]] = None,
    ):
        """
        Initialises a SceptrePlanExecutor, generates the launch order, threads
        and intial Stack Statuses.

        :param command: The command to execute on the Stack.

        :param launch_order: A list containing sets of Stacks that can be executed concurrently.

        :param max_concurrency: Maximum number of threads to use for concurrent execution.
                                If None, uses the natural concurrency limit based on the largest batch.

        :param dependencies: The Stacks that must finish before each Stack starts. A Stack without an
                             entry starts immediately. If None, each Stack waits for all the Stacks
                             in the earlier sets of the launch_order.
        """

        self.logger = logging.getLogger(__name__)
        self.command = command
        self.launch_order = launch_order
        # Select the number of threads based upon the max batch size,
        # or use 1 if all batches are empty
        natural_concurrency = len(max(launch_order, key=len)) or 1
        if max_concurrency is not None and max_concurrency > 0:
            self.num_threads = min(max_concurrency, natural_concurrency)
        else:
            self.num_threads = natural_concurrency

        if dependencies is None:
            dependencies = self._get_dependencies_on_earlier_batches()
        self.dependencies = dependencies

    def execute(self, *args):
        """
        Execute is responsible for executing the Stacks in the launch_order. A Stack starts when
        all the Stacks it depends on have finished, so it never waits for an unrelated Stack.

        If a Stack raises an error, no other Stack starts. The Stacks that are already in progress
        finish before the error is raised.

        :param args: Any arguments that should be passed through to the
                StackAction being called.
        """
        responses = {}
        stacks = set().union(*self.launch_order)
        # Only a Stack in the launch_order can finish, so waiting for any other would never end.
        waiting = {
            stack: stacks.intersection(self.dependencies.get(stack, ()))
            for stack in stacks
        }

        with ThreadPoolExecutor(max_workers=self.num_threads) as executor:
            running = set()
            while waiting or running:
                ready = [stack for stack, pending in waiting.items() if not pending]
                # Submit a Stack only when a thread is free. The pool runs each Stack in its queue,
                # also after a different Stack raised an error.
                for stack in ready[: self.num_threads - len(running)]:
                    del waiting[stack]
                    running.add(executor.submit(self._execute, stack, *args))

                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    stack, status = future.result()
                    responses[stack] = status
                    for pending in waiting.values():
                        pending.discard(stack)

        return responses

    def _get_dependencies_on_earlier_batches(self) -> Dict[Stack, Set[Stack]]:
        dependencies = {}
        earlier = set()
        for batch in self.launch_order:
            for stack in batch:
                dependencies[stack] = set(earlier)
            earlier.update(batch)
        return dependencies

    def _execute(self, stack, *args):
        actions = StackActions(stack)
        result = getattr(actions, self.command)(*args)
        return stack, result
