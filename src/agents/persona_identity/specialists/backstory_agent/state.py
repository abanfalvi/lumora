from typing import NotRequired

from ....send_backs import SendBackState


class BackstoryState(SendBackState):
    influencer_name: str
    artifact: NotRequired[str]
