import { useState } from "react";
import { Folder, FolderOpen } from "lucide-react";
import type { Influencer } from "../types";

interface Props {
  influencer: Influencer;
  size?: number;
  open?: boolean;
}

/** The influencer's first sample image; a folder icon until the persona workflow has generated one. */
export function Avatar({ influencer, size = 22, open = false }: Props) {
  const [failed, setFailed] = useState(false);
  if (influencer.avatar_url && !failed) {
    return (
      <img
        className="avatar"
        src={influencer.avatar_url}
        alt=""
        width={size}
        height={size}
        onError={() => setFailed(true)}
      />
    );
  }
  const Icon = open ? FolderOpen : Folder;
  return <Icon size={Math.round(size * 0.82)} className="avatar-fallback" />;
}
