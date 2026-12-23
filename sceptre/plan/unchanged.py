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

from typing import List, Optional

import yaml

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

# CloudFormation can change the resources of a Stack whose template contains one
# of these texts, although the template, the parameters and the tags did not
# change. A macro can give a different result at each update, a nested stack
# reads its own template at each update, and a module is read again in its
# default version at each update. The search is on the text of the template, so
# a comment that contains one of them also prevents the skip.
DYNAMIC_TEMPLATE_MARKERS = (
    "Fn::Transform",
    "!Transform",
    "AWS::CloudFormation::Stack",
    "::MODULE",
)

# DescribeStacks returns this text in place of the value of a NoEcho parameter.
NO_ECHO_VALUE = "****"

# The base loader makes each scalar a string and ignores the tags of the
# CloudFormation short forms, such as !Ref. A default value is thus the text
# that the template holds, with no conversion to a number or a boolean.
_TemplateLoader = getattr(yaml, "CBaseLoader", yaml.BaseLoader)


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

    for marker in DYNAMIC_TEMPLATE_MARKERS:
        if marker in template_body:
            return f"the template contains '{marker}'"

    template = _load_template(template_body)
    if template is None:
        return "the local template cannot be read"

    # A transform, for example AWS::Serverless-2016-10-31, can give a different
    # result at each update.
    if "Transform" in template:
        return "the template has a transform"

    declared_parameters = template.get("Parameters")
    if not isinstance(declared_parameters, dict):
        declared_parameters = {}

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
    if deployed_template != template_body:
        if not template_body.isascii():
            # CloudFormation can return "?" in place of a character that is not
            # ASCII. The text of such a template is then never the same as the
            # deployed text. The reason tells the user what to change.
            return (
                "the template is different. It has a character that is not ASCII, "
                "which CloudFormation can return as '?'"
            )
        return "the template is different"
    return None


def _find_parameter_change(
    deployed_parameters: List[dict], parameters: List[dict], declared_parameters: dict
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


def _load_template(template_body: str) -> Optional[dict]:
    try:
        template = yaml.load(template_body, Loader=_TemplateLoader)
    except yaml.YAMLError:
        return None
    return template if isinstance(template, dict) else None


def _is_default(deployed_value: Optional[str], declaration: Optional[dict]) -> bool:
    if not isinstance(declaration, dict):
        return False
    default = declaration.get("Default")
    # A default that is a list or a mapping is not a default that this module
    # can compare.
    if not isinstance(default, str) or not isinstance(deployed_value, str):
        return False
    if deployed_value == default:
        return True
    if "List" in str(declaration.get("Type")):
        # CloudFormation ignores the spaces around the items of a list.
        return _items(deployed_value) == _items(default)
    return False


def _items(value: str) -> List[str]:
    return [item.strip() for item in value.split(",")]
