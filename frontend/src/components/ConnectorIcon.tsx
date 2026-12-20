import type { ProviderOption } from "../types";

/** The provider's icon: an image URL, a text mark, or a letter avatar. */
export function ConnectorIcon({
  provider,
  className,
}: {
  provider: Pick<ProviderOption, "display_name" | "icon">;
  className?: string;
}) {
  return (
    <span className={className} aria-hidden="true">
      {provider.icon.startsWith("http") ? (
        <img src={provider.icon} alt="" />
      ) : (
        provider.icon || provider.display_name.charAt(0).toUpperCase()
      )}
    </span>
  );
}
