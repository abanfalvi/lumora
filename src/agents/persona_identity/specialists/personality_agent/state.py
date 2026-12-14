from ....send_backs import SendBackState
from typing_extensions import NotRequired

class PersonalityState(SendBackState):
    influencer_name: str
    voice_name: NotRequired[str]
    artifact: NotRequired[str]