from ....send_backs import SendBackState
from typing_extensions import NotRequired

class BackstoryState(SendBackState):
    influencer_name: str
    artifact: NotRequired[str]