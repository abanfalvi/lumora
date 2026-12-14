from ....send_backs import SendBackState
from typing_extensions import NotRequired

class CharacterState(SendBackState):
    influencer_name: NotRequired[str]
    artifact: NotRequired[str]
    # character_description: NotRequired[str]