# -*- coding: utf-8 -*-
import pytest

from sceptre.plan import unchanged

NOTIFICATION = "arn:aws:sns:eu-west-1:111111111111:stack-events"
ROLE = "arn:aws:iam::111111111111:role/cloudformation"

TEMPLATE = """---
AWSTemplateFormatVersion: "2010-09-09"
Description: A topic
Parameters:
  Name:
    Type: String
  Size:
    Type: Number
    Default: 5
  Enabled:
    Type: String
    Default: false
  Zones:
    Type: CommaDelimitedList
    Default: "a, b"
  ImageTag:
    Type: AWS::SSM::Parameter::Value<String>
  Ami:
    Type: AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>
    Default: /aws/service/ami/latest
Resources:
  Topic:
    Type: AWS::SNS::Topic
    Properties:
      DisplayName: !Ref Name
"""

PARAMETERS = [
    {"ParameterKey": "Name", "ParameterValue": "a-name"},
    {"ParameterKey": "ImageTag", "ParameterValue": "/deployments/app"},
]

TAGS = [{"Key": "team", "Value": "platform"}]


def deployed_parameters(**overrides):
    """
    Returns the parameters of a deployed Stack that has no difference from the
    local Stack. A value of None in the overrides removes that parameter.
    """
    values = {
        "Name": "a-name",
        "Size": "5",
        "Enabled": "false",
        "Zones": "a,b",
        "ImageTag": "/deployments/app",
        "Ami": "/aws/service/ami/latest",
    }
    values.update(overrides)
    return [
        {"ParameterKey": key, "ParameterValue": value}
        for key, value in values.items()
        if value is not None
    ]


def deployed_stack(**overrides):
    """Returns the description of a deployed Stack with no difference."""
    stack = {
        "StackName": "stack",
        "StackStatus": "UPDATE_COMPLETE",
        "Parameters": deployed_parameters(),
        "Tags": [{"Key": "team", "Value": "platform"}],
        "NotificationARNs": [NOTIFICATION],
        "RoleARN": ROLE,
    }
    stack.update(overrides)
    return stack


def find_config_change(**overrides):
    arguments = {
        "deployed_stack": deployed_stack(),
        "template_body": TEMPLATE,
        "parameters": PARAMETERS,
        "tags": TAGS,
        "notifications": [NOTIFICATION],
        "role_arn": ROLE,
    }
    arguments.update(overrides)
    return unchanged.find_config_change(**arguments)


class TestFindConfigChange:
    def test_no_difference__returns_none(self):
        assert find_config_change() is None

    @pytest.mark.parametrize("status", sorted(unchanged.COMPARABLE_STATUSES))
    def test_status_that_can_be_compared__returns_none(self, status):
        assert (
            find_config_change(deployed_stack=deployed_stack(StackStatus=status))
            is None
        )

    @pytest.mark.parametrize(
        "status",
        [
            "CREATE_IN_PROGRESS",
            "UPDATE_IN_PROGRESS",
            "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
            "UPDATE_ROLLBACK_IN_PROGRESS",
            "UPDATE_ROLLBACK_FAILED",
            "UPDATE_FAILED",
            "ROLLBACK_COMPLETE",
            "REVIEW_IN_PROGRESS",
            "DELETE_FAILED",
            None,
        ],
    )
    def test_status_that_cannot_be_compared__returns_the_status(self, status):
        change = find_config_change(deployed_stack=deployed_stack(StackStatus=status))
        assert change == f"the stack is in the {status} state"

    @pytest.mark.parametrize(
        "tags",
        [
            pytest.param([{"Key": "team", "Value": "other"}], id="different value"),
            pytest.param(
                TAGS + [{"Key": "cost", "Value": "1"}], id="one more local tag"
            ),
            pytest.param([], id="one less local tag"),
        ],
    )
    def test_different_tags__returns_a_change(self, tags):
        assert find_config_change(tags=tags) == "the tags are different"

    def test_no_tags_on_both_sides__returns_none(self):
        stack = deployed_stack()
        del stack["Tags"]
        assert find_config_change(deployed_stack=stack, tags=[]) is None

    def test_different_notifications__returns_a_change(self):
        change = find_config_change(notifications=[NOTIFICATION, NOTIFICATION + "-2"])
        assert change == "the notifications are different"

    def test_same_notifications_in_a_different_order__returns_none(self):
        notifications = [NOTIFICATION, NOTIFICATION + "-2"]
        stack = deployed_stack(NotificationARNs=list(reversed(notifications)))
        assert (
            find_config_change(deployed_stack=stack, notifications=notifications)
            is None
        )

    @pytest.mark.parametrize("notifications", [None, []])
    def test_no_notifications_on_both_sides__returns_none(self, notifications):
        stack = deployed_stack()
        del stack["NotificationARNs"]
        assert (
            find_config_change(deployed_stack=stack, notifications=notifications)
            is None
        )

    def test_different_role__returns_a_change(self):
        change = find_config_change(role_arn=ROLE + "-2")
        assert change == "the CloudFormation service role is different"

    def test_local_role_and_no_deployed_role__returns_a_change(self):
        stack = deployed_stack()
        del stack["RoleARN"]
        change = find_config_change(deployed_stack=stack)
        assert change == "the CloudFormation service role is different"

    def test_no_local_role__keeps_the_deployed_role__returns_none(self):
        assert find_config_change(role_arn=None) is None

    @pytest.mark.parametrize(
        "resource,part",
        [
            pytest.param(
                "  Include:\n    Fn::Transform:\n      Name: AWS::Include\n",
                "the Fn::Transform function",
                id="Fn::Transform",
            ),
            pytest.param(
                "  Include: !Transform {Name: AWS::Include}\n",
                "the Fn::Transform function",
                id="!Transform",
            ),
            pytest.param(
                "  Nested:\n    Type: AWS::CloudFormation::Stack\n",
                "a nested stack",
                id="nested stack",
            ),
            pytest.param(
                '  Nested:\n    Type: "AWS::CloudFormation::\\x53tack"\n',
                "a nested stack",
                id="nested stack with an escape sequence in the type",
            ),
            pytest.param(
                "  Module:\n    Type: My::Organization::Thing::MODULE\n",
                "a module",
                id="module",
            ),
            pytest.param(
                "  Subnet:\n    Type: AWS::EC2::Subnet\n    Properties:\n"
                '      AvailabilityZone: !Select [0, !GetAZs ""]\n',
                "the Fn::GetAZs function",
                id="!GetAZs",
            ),
            pytest.param(
                "  Subnet:\n    Type: AWS::EC2::Subnet\n    Properties:\n"
                '      AvailabilityZone:\n        Fn::Select: [0, {"Fn::GetAZs": ""}]\n',
                "the Fn::GetAZs function",
                id="Fn::GetAZs",
            ),
        ],
    )
    def test_template_with_a_dynamic_part__returns_a_change(self, resource, part):
        change = find_config_change(template_body=TEMPLATE + resource)
        assert change == f"the template has {part}"

    def test_template_with_a_dynamic_part_in_an_alias__returns_a_change(self):
        template = (
            TEMPLATE
            + "  First: &nested\n    Type: AWS::CloudFormation::Stack\n"
            + "  Second: *nested\n"
        )
        assert (
            find_config_change(template_body=template)
            == "the template has a nested stack"
        )

    def test_comment_with_the_name_of_a_dynamic_part__returns_none(self):
        template = TEMPLATE + "# This is not an AWS::CloudFormation::Stack.\n"
        assert find_config_change(template_body=template) is None

    @pytest.mark.parametrize(
        "old,new",
        [
            pytest.param("A topic", "A topic \u2014 for events", id="value"),
            pytest.param("Resources:", "# Caf\u00e9\nResources:", id="comment"),
        ],
    )
    def test_template_with_a_character_that_is_not_ascii__returns_a_change(
        self, old, new
    ):
        change = find_config_change(template_body=TEMPLATE.replace(old, new))
        assert change == "the template has a character that is not ASCII"

    def test_template_with_a_transform__returns_a_change(self):
        template = TEMPLATE + "Transform: AWS::Serverless-2016-10-31\n"
        assert (
            find_config_change(template_body=template) == "the template has a transform"
        )

    def test_template_with_a_property_that_contains_the_word_transform__returns_none(
        self,
    ):
        template = (
            TEMPLATE
            + "  Rule:\n    Type: AWS::WAFv2::RuleGroup\n    Properties:\n"
            + "      TextTransformations:\n        - Priority: 0\n          Type: NONE\n"
        )
        assert find_config_change(template_body=template) is None

    @pytest.mark.parametrize(
        "template",
        [
            pytest.param("---\nParameters: [unclosed\n", id="not YAML"),
            pytest.param("---\n- a\n- b\n", id="not a mapping"),
            pytest.param("", id="empty"),
            pytest.param("---\nResources: {}\n---\nResources: {}\n", id="2 documents"),
            pytest.param(
                "---\nResources: {}\nParameters: {}\nResources: {}\n",
                id="a key that occurs 2 times",
            ),
            pytest.param(
                "---\nBase: &base {Resources: {}}\n<<: *base\n", id="a merge key"
            ),
            pytest.param(
                "---\nParameters: text\nResources: {}\n",
                id="parameters that are not a mapping",
            ),
            pytest.param(
                "---\nParameters:\n  Name: {Type: String}\n  Name: {Type: String}\n",
                id="a parameter that occurs 2 times",
            ),
        ],
    )
    def test_template_that_cannot_be_read__returns_a_change(self, template):
        change = find_config_change(template_body=template)
        assert change == "the local template cannot be read"

    def test_json_template__returns_none(self):
        template = '---\n{"Parameters": {"Name": {"Type": "String"}}, "Resources": {}}'
        stack = deployed_stack(
            Parameters=[{"ParameterKey": "Name", "ParameterValue": "a-name"}]
        )
        parameters = [{"ParameterKey": "Name", "ParameterValue": "a-name"}]
        assert (
            find_config_change(
                deployed_stack=stack, template_body=template, parameters=parameters
            )
            is None
        )

    def test_template_and_stack_without_parameters__returns_none(self):
        template = "---\nResources:\n  Topic:\n    Type: AWS::SNS::Topic\n"
        stack = deployed_stack()
        del stack["Parameters"]
        assert (
            find_config_change(
                deployed_stack=stack, template_body=template, parameters=[]
            )
            is None
        )


class TestFindConfigChangeParameters:
    def test_different_value__returns_the_name_and_not_the_values(self):
        stack = deployed_stack(Parameters=deployed_parameters(Name="deployed-name"))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Name is different"

    def test_local_value_that_is_not_a_string__returns_a_change(self):
        parameters = PARAMETERS + [{"ParameterKey": "Size", "ParameterValue": 5}]
        assert (
            find_config_change(parameters=parameters)
            == "the parameter Size is different"
        )

    @pytest.mark.parametrize("value", ["line 1\nline 2", "line 1\r\nline 2"])
    def test_same_value_with_a_line_break__returns_a_change(self, value):
        # botocore can give a line feed for a carriage return of the deployed value.
        parameters = [{"ParameterKey": "Name", "ParameterValue": value}, PARAMETERS[1]]
        stack = deployed_stack(Parameters=deployed_parameters(Name=value))
        change = find_config_change(deployed_stack=stack, parameters=parameters)
        assert change == "the parameter Name has a line break"

    def test_local_parameter_that_is_not_deployed__returns_a_change(self):
        stack = deployed_stack(Parameters=deployed_parameters(ImageTag=None))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter ImageTag is not in the deployed stack"

    def test_no_echo_parameter_that_the_config_passes__returns_a_change(self):
        stack = deployed_stack(Parameters=deployed_parameters(Name="****"))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Name is NoEcho"

    def test_no_echo_parameter_that_the_config_does_not_pass__returns_a_change(self):
        stack = deployed_stack(Parameters=deployed_parameters(Size="****"))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Size is NoEcho"

    def test_ssm_parameter_with_a_new_value_in_ssm__returns_none(self):
        # CloudFormation gives the value that it read at the last update in
        # ResolvedValue. The comparison does not read SSM, so it has no current
        # value to compare with.
        parameters = deployed_parameters()
        for parameter in parameters:
            if parameter["ParameterKey"] in ("ImageTag", "Ami"):
                parameter["ResolvedValue"] = "the-value-at-the-last-update"
        stack = deployed_stack(Parameters=parameters)
        assert find_config_change(deployed_stack=stack) is None

    def test_ssm_parameter_with_a_different_name__returns_a_change(self):
        stack = deployed_stack(
            Parameters=deployed_parameters(ImageTag="/deployments/other")
        )
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter ImageTag is different"

    def test_parameter_that_is_not_passed_and_has_the_default__returns_none(self):
        # Size, Enabled, Zones and Ami have the default value in deployed_stack().
        assert find_config_change() is None

    @pytest.mark.parametrize(
        "key,value",
        [
            ("Size", "6"),
            ("Size", "5.0"),
            ("Enabled", "true"),
            ("Enabled", "False"),
            ("Ami", "/aws/service/ami/other"),
        ],
    )
    def test_parameter_that_is_not_passed_and_does_not_have_the_default__returns_a_change(
        self, key, value
    ):
        stack = deployed_stack(Parameters=deployed_parameters(**{key: value}))
        change = find_config_change(deployed_stack=stack)
        assert change == f"the parameter {key} does not have the default value"

    @pytest.mark.parametrize(
        "default",
        [
            pytest.param("5", id="integer"),
            pytest.param("0", id="zero"),
            pytest.param("-5", id="negative integer"),
            pytest.param("123456789012345", id="integer with 15 digits"),
            pytest.param("true", id="boolean true"),
            pytest.param("false", id="boolean false"),
            pytest.param("a-name", id="plain text"),
            pytest.param("10.0.0.0/16", id="plain text that starts with a number"),
            pytest.param("1.2.3", id="version"),
            pytest.param("/aws/service/ami/latest", id="path"),
            pytest.param('"010"', id="quoted octal number"),
            pytest.param("'1.30'", id="quoted decimal number"),
            pytest.param('"Yes"', id="quoted boolean"),
            pytest.param('""', id="quoted empty text"),
            pytest.param('"~"', id="quoted null"),
        ],
    )
    def test_default_whose_text_is_its_value__compares_the_text(self, default):
        template = TEMPLATE.replace("Default: 5\n", f"Default: {default}\n")
        value = default.strip("\"'")
        stack = deployed_stack(Parameters=deployed_parameters(Size=value))
        assert find_config_change(deployed_stack=stack, template_body=template) is None

        stack = deployed_stack(Parameters=deployed_parameters(Size=value + "x"))
        change = find_config_change(deployed_stack=stack, template_body=template)
        assert change == "the parameter Size does not have the default value"

    @pytest.mark.parametrize(
        "default",
        [
            pytest.param("010", id="octal number"),
            pytest.param("0x1F", id="hexadecimal number"),
            pytest.param("0o17", id="octal number of YAML 1.2"),
            pytest.param("+5", id="integer with a plus sign"),
            pytest.param("1_000", id="integer with an underscore"),
            pytest.param("1234567890123456", id="integer with 16 digits"),
            pytest.param("-0", id="negative zero"),
            pytest.param("1.30", id="decimal number"),
            pytest.param("1.0", id="decimal number that is an integer"),
            pytest.param(".5", id="decimal number without a zero"),
            pytest.param("1e3", id="number with an exponent"),
            pytest.param("1:30", id="number in base 60"),
            pytest.param(".inf", id="infinity"),
            pytest.param("Yes", id="yes"),
            pytest.param("no", id="no"),
            pytest.param("On", id="on"),
            pytest.param("y", id="y"),
            pytest.param("True", id="boolean with an uppercase letter"),
            pytest.param("FALSE", id="boolean in uppercase letters"),
            pytest.param("~", id="null sign"),
            pytest.param("null", id="null"),
            pytest.param("2012-10-17", id="date"),
            pytest.param("!!str 010", id="number with a string tag"),
            pytest.param("!Ref Name", id="function"),
        ],
    )
    def test_default_whose_text_is_not_sure_to_be_its_value__returns_a_change(
        self, default
    ):
        # The config passed the text of the default before, and does not pass the
        # parameter now. CloudFormation then uses the value that its own parser
        # reads, which can be different from the text.
        template = TEMPLATE.replace("Default: 5\n", f"Default: {default}\n")
        value = default.split(" ")[-1]
        stack = deployed_stack(Parameters=deployed_parameters(Size=value))
        change = find_config_change(deployed_stack=stack, template_body=template)
        assert change == "the parameter Size does not have the default value"

    def test_default_without_a_value__returns_a_change(self):
        template = TEMPLATE.replace("Default: 5\n", "Default:\n")
        stack = deployed_stack(Parameters=deployed_parameters(Size=""))
        change = find_config_change(deployed_stack=stack, template_body=template)
        assert change == "the parameter Size does not have the default value"

    def test_default_with_a_line_break__returns_a_change(self):
        template = TEMPLATE.replace(
            "Default: 5\n", "Default: |\n      line 1\n      line 2\n"
        )
        stack = deployed_stack(Parameters=deployed_parameters(Size="line 1\nline 2\n"))
        change = find_config_change(deployed_stack=stack, template_body=template)
        assert change == "the parameter Size does not have the default value"

    def test_declaration_that_is_not_a_mapping__returns_a_change(self):
        template = TEMPLATE.replace(
            "  Size:\n    Type: Number\n    Default: 5\n", "  Size: 5\n"
        )
        change = find_config_change(template_body=template)
        assert change == "the parameter Size does not have the default value"

    def test_parameter_that_is_not_passed_and_has_no_default__returns_a_change(self):
        parameters = [PARAMETERS[1]]
        change = find_config_change(parameters=parameters)
        assert change == "the parameter Name does not have the default value"

    def test_deployed_parameter_that_the_template_does_not_declare__returns_a_change(
        self,
    ):
        stack = deployed_stack(Parameters=deployed_parameters(Removed="value"))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Removed does not have the default value"

    @pytest.mark.parametrize("value", ["a,b", "a, b", " a ,b "])
    def test_list_parameter_with_the_default_items__returns_none(self, value):
        stack = deployed_stack(Parameters=deployed_parameters(Zones=value))
        assert find_config_change(deployed_stack=stack) is None

    @pytest.mark.parametrize("value", ["a,c", "a", "a,b,c", "b,a"])
    def test_list_parameter_with_other_items__returns_a_change(self, value):
        stack = deployed_stack(Parameters=deployed_parameters(Zones=value))
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Zones does not have the default value"

    @pytest.mark.parametrize(
        "parameter_type", ["List<String>", "List<Number>", "List<AWS::EC2::Subnet::Id>"]
    )
    def test_list_type__ignores_the_spaces(self, parameter_type):
        template = TEMPLATE.replace("CommaDelimitedList", parameter_type)
        assert find_config_change(template_body=template) is None

    @pytest.mark.parametrize(
        "parameter_type",
        [
            "String",
            # The value of this type is the name of an SSM parameter and not a list.
            "AWS::SSM::Parameter::Value<List<String>>",
            "AWS::SSM::Parameter::Value<CommaDelimitedList>",
        ],
    )
    def test_type_that_is_not_a_list__compares_the_spaces(self, parameter_type):
        template = TEMPLATE.replace("CommaDelimitedList", parameter_type)
        change = find_config_change(template_body=template)
        assert change == "the parameter Zones does not have the default value"

    def test_default_that_is_not_a_scalar__returns_a_change(self):
        template = TEMPLATE.replace('Default: "a, b"', "Default: [a, b]")
        change = find_config_change(template_body=template)
        assert change == "the parameter Zones does not have the default value"

    def test_deployed_parameter_without_a_value__returns_a_change(self):
        parameters = deployed_parameters(Size=None) + [{"ParameterKey": "Size"}]
        stack = deployed_stack(Parameters=parameters)
        change = find_config_change(deployed_stack=stack)
        assert change == "the parameter Size does not have the default value"


class TestFindTemplateChange:
    def test_same_template__returns_none(self):
        assert unchanged.find_template_change(TEMPLATE, TEMPLATE) is None

    @pytest.mark.parametrize(
        "deployed",
        [
            pytest.param(
                TEMPLATE.replace("AWS::SNS::Topic", "AWS::SQS::Queue"), id="resource"
            ),
            pytest.param(TEMPLATE + "# A comment\n", id="comment"),
            pytest.param(TEMPLATE + "\n", id="line break at the end"),
            pytest.param(TEMPLATE[len("---\n") :], id="no document start"),
        ],
    )
    def test_different_template__returns_a_change(self, deployed):
        change = unchanged.find_template_change(TEMPLATE, deployed)
        assert change == "the template is different"

    def test_no_deployed_template__returns_a_change(self):
        change = unchanged.find_template_change(TEMPLATE, None)
        assert change == "the deployed template is not available"

    def test_deployed_template_that_boto3_read_as_json__returns_a_change(self):
        change = unchanged.find_template_change(TEMPLATE, {"Resources": {}})
        assert change == "the deployed template is not in the format that Sceptre sends"
