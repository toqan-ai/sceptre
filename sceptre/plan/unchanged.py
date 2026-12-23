# -*- coding: utf-8 -*-

"""
sceptre.plan.unchanged

This module compares a deployed Stack with the local Stack. StackActions uses it
for a Stack that sets ``skip_unchanged``, to make no UpdateStack call when the
call cannot change the Stack.

Each function returns a short description of the first difference that it
finds, or None when it finds no difference. A value that cannot be compared is
a difference. Thus a doubt always ends in an UpdateStack call, and
CloudFormation makes the decision. The descriptions go to the log, so they name
a parameter but never give a value.

The comparison reads no value from SSM Parameter Store. See ``skip_unchanged``
in the Stack Config documentation for the effect.
"""

import re
from typing import Dict, List, Optional

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

# The statuses of a Stack that has no operation in progress and that an
# UpdateStack call can update.
COMPARABLE_STATUSES = frozenset(
    {
        "CREATE_COMPLETE",
        "UPDATE_COMPLETE",
        "UPDATE_ROLLBACK_COMPLETE",
        "IMPORT_COMPLETE",
        "IMPORT_ROLLBACK_COMPLETE",
    }
)

# DescribeStacks returns this text in place of the value of a NoEcho parameter.
NO_ECHO_VALUE = "****"

# compose() makes the nodes of the template and constructs no value. Thus the
# short forms of CloudFormation, such as !Ref, need no constructor. A plain
# scalar gets its tag from the YAML 1.1 rules of the safe loader: 010 gets the
# tag of an integer, and "010" gets the tag of a string.
_TemplateLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_STRING_TAG = "tag:yaml.org,2002:str"
_INTEGER_TAG = "tag:yaml.org,2002:int"
_BOOLEAN_TAG = "tag:yaml.org,2002:bool"
_MERGE_TAG = "tag:yaml.org,2002:merge"

_QUOTED_STYLES = ("'", '"')

# The parts of a template that _find_dynamic_part finds: the short form of a
# function is the tag of a node, and the full form is a key. The type of a
# resource is the value of a scalar.
_DYNAMIC_TAGS = {
    "!Transform": "the Fn::Transform function",
    "!GetAZs": "the Fn::GetAZs function",
}
_DYNAMIC_SCALARS = {
    "Fn::Transform": "the Fn::Transform function",
    "Fn::GetAZs": "the Fn::GetAZs function",
    "AWS::CloudFormation::Stack": "a nested stack",
}
_MODULE_SUFFIX = "::MODULE"

# An integer with more than 15 digits is not in this form. A parser that reads
# it as a floating-point number does not keep each digit.
_CANONICAL_INTEGER = re.compile(r"^(?:0|-?[1-9][0-9]{0,14})$")

# A plain scalar that one YAML parser reads as a string and a different one
# reads as a number, a boolean or null. PyYAML reads 1e3 as a string, for
# example. CloudFormation uses its own parser, so the text of such a scalar is
# not sure to be the value that CloudFormation uses.
_NOT_SURE_TO_BE_TEXT = re.compile(
    r"""^(?:
        [-+]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9][0-9_]*)(?:[eE][-+]?[0-9]+)?
      | [-+]?0[xXoObB][0-9a-fA-F_]+
      | [-+]?[0-9][0-9_]*(?::[0-9]+)+(?:\.[0-9_]*)?
      | [-+]?\.(?:inf|Inf|INF)
      | \.(?:nan|NaN|NAN)
      | [yY] | [nN] | [yY][eE][sS] | [nN][oO] | [oO][nN] | [oO][fF][fF]
      | [tT][rR][uU][eE] | [fF][aA][lL][sS][eE] | [nN][uU][lL][lL] | ~
    )?$""",
    re.VERBOSE,
)


class _NotComparable(Exception):
    """The template has a structure that this module does not compare."""


def find_config_change(
    deployed_stack: dict,
    template_body: str,
    parameters: List[dict],
    tags: List[dict],
    notifications: Optional[list],
    role_arn: Optional[str],
) -> Optional[str]:
    """
    Compares the status, the tags, the notifications, the service role and the
    parameters of a deployed Stack with the local ones. It makes no call to AWS.

    :param deployed_stack: The description of the Stack from DescribeStacks.
    :param template_body: The local template, as Sceptre sends it.
    :param parameters: The parameters of the UpdateStack call.
    :param tags: The tags of the UpdateStack call.
    :param notifications: The notification ARNs of the UpdateStack call.
    :param role_arn: The CloudFormation service role of the local Stack.
    :returns: A description of the first difference, or None.
    """
    status = deployed_stack.get("StackStatus")
    if status not in COMPARABLE_STATUSES:
        return f"the stack is in the {status} state"

    local_tags = {tag["Key"]: tag["Value"] for tag in tags}
    deployed_tags = {
        tag["Key"]: tag["Value"] for tag in deployed_stack.get("Tags") or []
    }
    if local_tags != deployed_tags:
        return "the tags are different"

    if set(notifications or []) != set(deployed_stack.get("NotificationARNs") or []):
        return "the notifications are different"

    # An UpdateStack call without a role keeps the role of the Stack.
    if role_arn and role_arn != deployed_stack.get("RoleARN"):
        return "the CloudFormation service role is different"

    # CloudFormation can return "?" in place of a character that is not ASCII.
    # The deployed text of such a template is then not the text that
    # CloudFormation holds, and the comparison of the text has no meaning.
    if not template_body.isascii():
        return "the template has a character that is not ASCII"

    try:
        template = _mapping(_compose(template_body))
        dynamic_part = _find_dynamic_part(template)
        if dynamic_part is not None:
            return f"the template has {dynamic_part}"
        declared_parameters = (
            _mapping(template["Parameters"]) if "Parameters" in template else {}
        )
    except _NotComparable:
        return "the local template cannot be read"

    return _find_parameter_change(
        deployed_stack.get("Parameters") or [], parameters, declared_parameters
    )


def find_template_change(
    template_body: str, deployed_template: Optional[object]
) -> Optional[str]:
    """
    Compares the local template with the template of the deployed Stack.

    The comparison is on the text. A change to a comment is thus a difference,
    although CloudFormation makes no update for it. Such a Stack gets an
    UpdateStack call at each launch until an update stores the new template.

    :param template_body: The local template, as Sceptre sends it.
    :param deployed_template: The TemplateBody from GetTemplate with the stage
        Original, or None when the template is not available.
    :returns: A description of the difference, or None.
    """
    if deployed_template is None:
        return "the deployed template is not available"
    # Sceptre starts each template that it sends with "---", which is not JSON.
    # boto3 returns a dict only for a template that is JSON. Thus a dict here is
    # a template that Sceptre did not send.
    if not isinstance(deployed_template, str):
        return "the deployed template is not in the format that Sceptre sends"
    # Known limit: CloudFormation can return "?" in place of a character that is
    # not ASCII. If the deployed template has such a character and the local
    # template has "?" in the same place, the two texts are the same here.
    if deployed_template != template_body:
        return "the template is different"
    return None


def _find_parameter_change(
    deployed_parameters: List[dict],
    parameters: List[dict],
    declared_parameters: Dict[str, Node],
) -> Optional[str]:
    local = {
        parameter["ParameterKey"]: parameter["ParameterValue"]
        for parameter in parameters
    }
    # For a parameter with an SSM type, ParameterValue is the name of the SSM
    # parameter and ResolvedValue is the value that CloudFormation read at the
    # last update. Only the name is compared here.
    deployed = {
        parameter["ParameterKey"]: parameter.get("ParameterValue")
        for parameter in deployed_parameters
    }

    for key, value in local.items():
        if key not in deployed:
            return f"the parameter {key} is not in the deployed stack"
        if deployed[key] == NO_ECHO_VALUE:
            return f"the parameter {key} is NoEcho"
        if value != deployed[key]:
            return f"the parameter {key} is different"
        if _has_line_break(value):
            return f"the parameter {key} has a line break"

    # A deployed parameter that the config does not pass gets the default of the
    # template at an update. That is a change if the deployed value is not that
    # default: the config passed a different value before.
    for key, value in deployed.items():
        if key in local:
            continue
        if value == NO_ECHO_VALUE:
            return f"the parameter {key} is NoEcho"
        if not _is_default(value, declared_parameters.get(key)):
            return f"the parameter {key} does not have the default value"

    return None


def _compose(template_body: str) -> Node:
    try:
        return yaml.compose(template_body, Loader=_TemplateLoader)
    except yaml.YAMLError:
        raise _NotComparable()


def _mapping(node: Optional[Node]) -> Dict[str, Node]:
    """
    Gives the values of a mapping node by the text of their keys.
    """
    if not isinstance(node, MappingNode):
        raise _NotComparable()
    values = {}
    for key, value in node.value:
        # A merge key and a key that occurs two times have no sure meaning.
        if (
            not isinstance(key, ScalarNode)
            or key.tag == _MERGE_TAG
            or key.value in values
        ):
            raise _NotComparable()
        values[key.value] = value
    return values


def _find_dynamic_part(template: Dict[str, Node]) -> Optional[str]:
    """
    Finds a part of the template for which CloudFormation can change the
    resources of the Stack, although the template, the parameters and the tags
    did not change. A macro can give a different result at each update, a
    nested stack reads its own template at each update, a module is read again
    in its default version, and Fn::GetAZs reads the Availability Zones of the
    account.

    The search is on the values of the nodes and not on the text of the
    template. A quoted scalar can hold an escape sequence, and its text is then
    not its value.
    """
    # A transform, for example AWS::Serverless-2016-10-31.
    if "Transform" in template:
        return "a transform"

    seen = set()
    nodes = list(template.values())
    while nodes:
        node = nodes.pop()
        # An alias can put one node in the template more than one time.
        if id(node) in seen:
            continue
        seen.add(id(node))

        if node.tag in _DYNAMIC_TAGS:
            return _DYNAMIC_TAGS[node.tag]
        if isinstance(node, ScalarNode):
            if node.value in _DYNAMIC_SCALARS:
                return _DYNAMIC_SCALARS[node.value]
            if node.value.endswith(_MODULE_SUFFIX):
                return "a module"
        elif isinstance(node, SequenceNode):
            nodes.extend(node.value)
        elif isinstance(node, MappingNode):
            # The keys are also nodes. The full form of a function is a key.
            for key, value in node.value:
                nodes.extend((key, value))
    return None


def _is_default(deployed_value: Optional[str], declaration: Optional[Node]) -> bool:
    if not isinstance(deployed_value, str) or _has_line_break(deployed_value):
        return False
    try:
        fields = _mapping(declaration)
    except _NotComparable:
        return False

    default = _default_text(fields.get("Default"))
    if default is None:
        return False
    if deployed_value == default:
        return True

    parameter_type = fields.get("Type")
    if isinstance(parameter_type, ScalarNode) and (
        parameter_type.value == "CommaDelimitedList"
        or parameter_type.value.startswith("List<")
    ):
        # CloudFormation ignores the spaces around the items of a list.
        return _items(deployed_value) == _items(default)
    return False


def _default_text(node: Optional[Node]) -> Optional[str]:
    """
    Gives the value that CloudFormation uses for a default, or None when the
    text of the template is not sure to be that value.

    The template can hold 1.30 or 010 as a default with no quotes. A YAML parser
    reads these as the numbers 1.3 and 8, and CloudFormation then does not use
    the text of the template. Only these defaults are sure: a quoted scalar, a
    plain scalar that each YAML parser reads as a string, an integer of at most
    15 digits in its usual form, and the booleans true and false.
    """
    if not isinstance(node, ScalarNode) or _has_line_break(node.value):
        return None
    if node.tag == _STRING_TAG:
        if node.style in _QUOTED_STYLES or not _NOT_SURE_TO_BE_TEXT.match(node.value):
            return node.value
        return None
    if node.tag == _INTEGER_TAG and _CANONICAL_INTEGER.match(node.value):
        return node.value
    if node.tag == _BOOLEAN_TAG and node.value in ("true", "false"):
        return node.value
    return None


def _has_line_break(value: object) -> bool:
    # The XML parser of botocore changes a carriage return to a line feed. The
    # deployed value of a text with line breaks is thus not sure to be the
    # value that CloudFormation holds.
    return isinstance(value, str) and ("\n" in value or "\r" in value)


def _items(value: str) -> List[str]:
    return [item.strip() for item in value.split(",")]
