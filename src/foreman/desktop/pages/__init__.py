"""The screens, in the order they appear in the navigation."""

from foreman.desktop.context import Context
from foreman.desktop.pages.activity import ActivityPage
from foreman.desktop.pages.agents import AgentsPage
from foreman.desktop.pages.base import Page
from foreman.desktop.pages.dashboard import DashboardPage
from foreman.desktop.pages.history import HistoryPage
from foreman.desktop.pages.home import HomePage
from foreman.desktop.pages.memory import MemoryPage
from foreman.desktop.pages.models import ModelsPage
from foreman.desktop.pages.projects import ProjectsPage
from foreman.desktop.pages.settings import SettingsPage
from foreman.desktop.pages.workflow import WorkflowPage


def build_pages(ctx: Context) -> list[Page]:
    return [
        HomePage(ctx),
        HistoryPage(ctx),
        DashboardPage(ctx),
        ProjectsPage(ctx),
        AgentsPage(ctx),
        ModelsPage(ctx),
        WorkflowPage(ctx),
        ActivityPage(ctx),
        MemoryPage(ctx),
        SettingsPage(ctx),
    ]
