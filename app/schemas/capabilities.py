#!/usr/bin/env python3
#
# app/schemas/capabilities.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Capability identifiers shared by Settings_Registry, DMS_Adapter_Contract and Capability_Matrix."""

from __future__ import annotations

from enum import StrEnum


class Capability(StrEnum):
    """A function of the mail server whose availability is detected and gated per DMS version."""

    VERSION_DETECTION = "version_detection"
    SERVICE_STATUS = "service_status"
    SERVICE_PROFILE = "service_profile"
    MAILBOX_MANAGEMENT = "mailbox_management"
    CREDENTIAL_CHANGE = "credential_change"
    ALIAS_MANAGEMENT = "alias_management"
    QUOTA_TARGET = "quota_target"
    QUOTA_USAGE = "quota_usage"
    DOMAIN_LISTING = "domain_listing"
    DKIM_STATUS = "dkim_status"
    RSPAMD = "rspamd"
    SPAM_STATISTICS = "spam_statistics"
    SPAM_TRAINING = "spam_training"
    MAIL_QUEUE_READ = "mail_queue_read"
    MAIL_QUEUE_WRITE = "mail_queue_write"
    LOG_ACCESS = "log_access"
    CONFIG_STATE_READ = "config_state_read"
    CONFIG_CHANGE_DETECTION = "config_change_detection"
    DEPLOYMENT_EXPORT = "deployment_export"
    DEPLOYMENT_STATE_READ = "deployment_state_read"
    START_SETTINGS = "start_settings"
