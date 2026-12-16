import { describe, expect, it } from "vitest";
import { getLaunchFilmAssetUrl } from "../launch-film-assets";

describe("getLaunchFilmAssetUrl", () => {
  it("uses the packaged video directory when no CDN base is configured", () => {
    expect(getLaunchFilmAssetUrl("video", "")).toBe(
      "/videos/247ai-every-call-answered.mp4",
    );
    expect(getLaunchFilmAssetUrl("video720p", "")).toBe(
      "/videos/247ai-every-call-answered-720p.mp4",
    );
  });

  it("uses a normalized CDN directory for all film assets", () => {
    const cdn = "https://media.247ai.live/247ai-launch-film-v2-example";
    expect(getLaunchFilmAssetUrl("captions", `  ${cdn}///  `)).toBe(
      `${cdn}/247ai-every-call-answered-en.vtt`,
    );
    expect(getLaunchFilmAssetUrl("poster", cdn)).toBe(
      `${cdn}/247ai-every-call-answered-poster.jpg`,
    );
  });
});
