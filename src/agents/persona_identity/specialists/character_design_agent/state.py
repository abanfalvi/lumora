from typing import NotRequired

from ....send_backs import SendBackState


class CharacterState(SendBackState):
    influencer_name: NotRequired[str]
    artifact: NotRequired[str]
    # character_description: NotRequired[str]
