# -*- coding: utf-8 -*-
import logging
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from sceptre.exceptions import RetryLimitExceededError
from sceptre.hooks import Hook
from sceptre.plan.actions import StackActions
from sceptre.stack import Stack
from sceptre.stack_status import StackStatus
from sceptre.template import Template

NOTIFICATION = "arn:aws:sns:eu-west-1:111111111111:stack-events"
ROLE = "arn:aws:iam::111111111111:role/cloudformation"
EXTERNAL_NAME = "project-prod-app-stack"

TEMPLATE_BODY = """---
Parameters:
  Name:
    Type: String
  Size:
    Type: Number
    Default: 5
Resources:
  Topic:
    Type: AWS::SNS::Topic
    Properties:
      DisplayName: !Ref Name
"""


def client_error(code, message):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Operation")


class RecordingHook(Hook):
    """
    A hook that adds its argument to a list. A Stack makes a copy of each hook
    that it gets, so the list is on the class.
    """

    runs = []

    def run(self):
        self.runs.append(self.argument)


class CallingHook(Hook):
    """
    A hook that calls a function. A Stack makes a copy of each hook that it
    gets, so the function is on the class.
    """

    function = None

    def run(self):
        type(self).function()


class TestSkipUnchanged:
    """
    The tests give the calls to AWS in ``self.commands``. In update(), a Stack
    with no difference gets a describe_stacks call and a get_template call, and
    no update_stack call. launch() makes one more describe_stacks call before
    update(), to get the status of the Stack.
    """

    def setup_method(self, test_method):
        self.patcher_connection_manager = patch(
            "sceptre.plan.actions.ConnectionManager"
        )
        self.patcher_connection_manager.start()
        self.patcher_wait_for_completion = patch(
            "sceptre.plan.actions.StackActions._wait_for_completion",
            return_value=StackStatus.COMPLETE,
        )
        self.mock_wait_for_completion = self.patcher_wait_for_completion.start()

        RecordingHook.runs = []
        self.stack = Stack(
            name="prod/app/stack",
            project_code="project",
            template_path="template.yaml",
            region="eu-west-1",
            parameters={"Name": "a-name"},
            tags={"team": "platform"},
            notifications=[NOTIFICATION],
            cloudformation_service_role=ROLE,
            external_name=EXTERNAL_NAME,
            hooks={
                "before_update": [RecordingHook("before_update")],
                "after_update": [RecordingHook("after_update")],
            },
            skip_unchanged=True,
        )
        self.template = Mock(spec=Template)
        self.template.body = TEMPLATE_BODY
        self.template.get_boto_call_parameter.return_value = {
            "TemplateBody": TEMPLATE_BODY
        }
        self.stack._template = self.template

        # The deployed Stack has no difference from the local Stack.
        self.deployed_stack = {
            "StackName": EXTERNAL_NAME,
            "StackStatus": "UPDATE_COMPLETE",
            "Parameters": [
                {"ParameterKey": "Name", "ParameterValue": "a-name"},
                {"ParameterKey": "Size", "ParameterValue": "5"},
            ],
            "Tags": [{"Key": "team", "Value": "platform"}],
            "NotificationARNs": [NOTIFICATION],
            "RoleARN": ROLE,
        }
        self.deployed_template = TEMPLATE_BODY
        # The error that a command raises, by the name of the command.
        self.errors = {}

        self.commands = []
        self.update_stack_kwargs = None
        self.actions = StackActions(self.stack)
        self.actions.connection_manager.call.side_effect = self.call

    def teardown_method(self, test_method):
        self.patcher_wait_for_completion.stop()
        self.patcher_connection_manager.stop()

    def call(self, service, command, kwargs=None):
        assert service == "cloudformation"
        self.commands.append(command)
        if command in self.errors:
            raise self.errors[command]
        if command == "describe_stacks":
            if self.deployed_stack is None:
                raise client_error(
                    "ValidationError", f"Stack with id {EXTERNAL_NAME} does not exist"
                )
            return {"Stacks": [self.deployed_stack]}
        if command == "get_template":
            assert kwargs == {"StackName": EXTERNAL_NAME, "TemplateStage": "Original"}
            return {"TemplateBody": self.deployed_template}
        if command == "update_stack":
            self.update_stack_kwargs = kwargs
            return {"StackId": "stack-id"}
        raise AssertionError(f"Unexpected call: {command}")

    def test_update__no_change__makes_no_update_stack_call(self):
        status = self.actions.update()

        assert status == StackStatus.COMPLETE
        assert self.commands == ["describe_stacks", "get_template"]
        self.template.get_boto_call_parameter.assert_not_called()
        self.mock_wait_for_completion.assert_not_called()

    def test_update__no_change__runs_the_hooks(self):
        self.actions.update()

        assert RecordingHook.runs == ["before_update", "after_update"]

    def test_update__no_change__logs_the_skip(self, caplog):
        with caplog.at_level(logging.INFO):
            self.actions.update()

        assert "prod/app/stack - No changes found. Update skipped." in caplog.messages

    def test_update__different_parameter__updates_the_stack(self):
        self.deployed_stack["Parameters"][0]["ParameterValue"] = "deployed-name"

        status = self.actions.update()

        assert status == StackStatus.COMPLETE
        # The parameters already show a difference, so the template is not read.
        assert self.commands == ["describe_stacks", "update_stack"]
        assert self.update_stack_kwargs == {
            "StackName": EXTERNAL_NAME,
            "TemplateBody": TEMPLATE_BODY,
            "Parameters": [{"ParameterKey": "Name", "ParameterValue": "a-name"}],
            "Capabilities": [
                "CAPABILITY_IAM",
                "CAPABILITY_NAMED_IAM",
                "CAPABILITY_AUTO_EXPAND",
            ],
            "RoleARN": ROLE,
            "NotificationARNs": [NOTIFICATION],
            "Tags": [{"Key": "team", "Value": "platform"}],
        }
        self.mock_wait_for_completion.assert_called_once()

    def test_update__different_template__updates_the_stack(self):
        self.deployed_template = TEMPLATE_BODY.replace("Default: 5", "Default: 6")

        self.actions.update()

        assert self.commands == ["describe_stacks", "get_template", "update_stack"]

    def test_update__change__logs_the_reason_without_a_value(self, caplog):
        self.deployed_stack["Parameters"][0]["ParameterValue"] = "deployed-name"

        with caplog.at_level(logging.INFO):
            self.actions.update()

        assert (
            "prod/app/stack - Update not skipped: the parameter Name is different"
            in caplog.messages
        )
        assert "deployed-name" not in caplog.text
        assert "a-name" not in caplog.text

    def test_update__change_that_cloudformation_does_not_see__returns_complete(self):
        self.deployed_template = TEMPLATE_BODY + "# A comment\n"
        self.mock_wait_for_completion.side_effect = client_error(
            "ValidationError", "No updates are to be performed."
        )

        status = self.actions.update()

        assert status == StackStatus.COMPLETE
        assert self.commands == ["describe_stacks", "get_template", "update_stack"]

    def test_update__stack_does_not_exist__makes_the_update_stack_call(self):
        self.deployed_stack = None

        self.actions.update()

        assert self.commands == ["describe_stacks", "update_stack"]

    def test_update__get_template_is_denied__makes_the_update_stack_call(self, caplog):
        self.errors["get_template"] = client_error("AccessDenied", "Not authorized")

        with caplog.at_level(logging.INFO):
            self.actions.update()

        assert self.commands == ["describe_stacks", "get_template", "update_stack"]
        assert (
            "prod/app/stack - Update not skipped: "
            "the deployed stack cannot be read (AccessDenied)" in caplog.messages
        )

    def test_update__deployed_template_is_not_available__makes_the_update_stack_call(
        self,
    ):
        self.errors["get_template"] = client_error("ValidationError", "No template")

        self.actions.update()

        assert self.commands == ["describe_stacks", "get_template", "update_stack"]

    @pytest.mark.parametrize(
        "error",
        [
            ReadTimeoutError(endpoint_url="https://cloudformation"),
            EndpointConnectionError(endpoint_url="https://cloudformation"),
            ConnectionClosedError(endpoint_url="https://cloudformation"),
            # ConnectionManager raises this error when the throttling does not stop.
            RetryLimitExceededError("Exceeded request limit 30 times. Aborting."),
        ],
        ids=lambda error: type(error).__name__,
    )
    @pytest.mark.parametrize(
        "command,commands",
        [
            ("describe_stacks", ["describe_stacks", "update_stack"]),
            ("get_template", ["describe_stacks", "get_template", "update_stack"]),
        ],
    )
    def test_update__comparison_has_no_answer_from_aws__makes_the_update_stack_call(
        self, command, commands, error, caplog
    ):
        self.errors[command] = error

        with caplog.at_level(logging.INFO):
            status = self.actions.update()

        assert status == StackStatus.COMPLETE
        assert self.commands == commands
        assert (
            "prod/app/stack - Update not skipped: "
            f"the deployed stack cannot be read ({type(error).__name__})"
            in caplog.messages
        )

    def test_update__error_that_is_not_from_the_comparison__is_raised(self):
        self.deployed_stack["Tags"] = []
        self.errors["update_stack"] = ReadTimeoutError(
            endpoint_url="https://cloudformation"
        )

        with pytest.raises(ReadTimeoutError):
            self.actions.update()

    @pytest.mark.parametrize(
        "status", ["UPDATE_IN_PROGRESS", "UPDATE_ROLLBACK_FAILED", "UPDATE_FAILED"]
    )
    def test_update__stack_is_not_in_a_complete_status__makes_the_update_stack_call(
        self, status
    ):
        self.deployed_stack["StackStatus"] = status

        self.actions.update()

        assert self.commands == ["describe_stacks", "update_stack"]

    def test_update__option_is_off__makes_no_comparison(self):
        self.stack.skip_unchanged = False

        self.actions.update()

        assert self.commands == ["update_stack"]

    def test_launch__no_change__makes_no_update_stack_call(self):
        status = self.actions.launch()

        assert status == StackStatus.COMPLETE
        assert self.commands == ["describe_stacks", "describe_stacks", "get_template"]
        self.template.get_boto_call_parameter.assert_not_called()

    def test_launch__change__updates_the_stack(self):
        self.deployed_stack["Tags"] = []

        self.actions.launch()

        assert self.commands == ["describe_stacks", "describe_stacks", "update_stack"]

    @pytest.mark.parametrize(
        "key,value",
        [
            ("StackStatus", "UPDATE_IN_PROGRESS"),
            ("Tags", [{"Key": "team", "Value": "a-different-team"}]),
        ],
    )
    def test_launch__stack_changes_while_a_hook_runs__makes_the_update_stack_call(
        self, key, value
    ):
        # launch() reads the status of the Stack before the hooks run. The
        # comparison must not use that answer: here a different process updates
        # the Stack while the before_update hook runs.
        def update_from_a_different_process():
            self.deployed_stack[key] = value

        CallingHook.function = update_from_a_different_process
        self.stack.hooks = {"before_update": [CallingHook()]}

        self.actions.launch()

        assert self.commands == ["describe_stacks", "describe_stacks", "update_stack"]

    def test_launch__option_is_off__makes_the_update_stack_call(self):
        self.stack.skip_unchanged = False

        self.actions.launch()

        assert self.commands == ["describe_stacks", "update_stack"]

    @patch("sceptre.plan.actions.StackActions.create")
    def test_launch__stack_does_not_exist__creates_the_stack(self, mock_create):
        self.deployed_stack = None
        mock_create.return_value = StackStatus.COMPLETE

        status = self.actions.launch()

        assert status == StackStatus.COMPLETE
        mock_create.assert_called_once_with()
        assert self.commands == ["describe_stacks"]
