import torch
import torch.nn.functional as F

from .geometry import coords_grid, generate_window_grid, normalize_coords
from .transformer import attend_to_positions

# Positions of all images in the batch that local_correlation_softmax() does at once.
LOCAL_CORRELATION_PART = 8192


def global_correlation_softmax(feature0, feature1,
                               pred_bidir_flow=False,
                               ):
    # global correlation
    if pred_bidir_flow:
        feature0, feature1 = torch.cat((feature0, feature1), dim=0), torch.cat((feature1, feature0), dim=0)
    b, c, h, w = feature0.shape
    feature0 = feature0.view(b, c, -1).permute(0, 2, 1)  # [B, H*W, C]
    feature1 = feature1.view(b, c, -1).permute(0, 2, 1)  # [B, H*W, C]

    # flow from softmax
    init_grid = coords_grid(b, h, w).to(feature0.device)  # [B, 2, H, W]
    grid = init_grid.view(b, 2, -1).permute(0, 2, 1)  # [B, H*W, 2]

    # softmax over the correlation, times the position of every match: the same as attention.
    correspondence = attend_to_positions(feature0, feature1, grid).view(b, h, w, 2).permute(0, 3, 1, 2)  # [B, 2, H, W]

    # when predicting bidirectional flow, flow is the concatenation of forward flow and backward flow
    return correspondence - init_grid


def local_correlation_softmax(feature0, feature1, local_radius,
                              padding_mode='zeros',
                              ):
    b, c, h, w = feature0.size()
    coords_init = coords_grid(b, h, w).to(feature0.device)  # [B, 2, H, W]
    coords = coords_init.view(b, 2, -1).permute(0, 2, 1)  # [B, H*W, 2]

    local_h = 2 * local_radius + 1
    local_w = 2 * local_radius + 1

    window_grid = generate_window_grid(-local_radius, local_radius,
                                       -local_radius, local_radius,
                                       local_h, local_w, device=feature0.device)  # [2R+1, 2R+1, 2]
    window_grid = window_grid.reshape(-1, 2).repeat(b, 1, 1, 1)  # [B, 1, (2R+1)^2, 2]
    feature0_view = feature0.permute(0, 2, 3, 1).view(b, h * w, 1, c)  # [B, H*W, 1, C]

    # The window around every position holds (2R+1)^2 feature vectors, several GB for a 1080p
    # frame at once, so the positions are done in parts.
    correspondence = []
    for part, query in zip(coords.split(LOCAL_CORRELATION_PART // b, dim=1),
                           feature0_view.split(LOCAL_CORRELATION_PART // b, dim=1)):
        sample_coords = part.unsqueeze(-2) + window_grid  # [B, N, (2R+1)^2, 2]

        # exclude coords that are out of image space
        valid_x = (sample_coords[:, :, :, 0] >= 0) & (sample_coords[:, :, :, 0] < w)  # [B, N, (2R+1)^2]
        valid_y = (sample_coords[:, :, :, 1] >= 0) & (sample_coords[:, :, :, 1] < h)  # [B, N, (2R+1)^2]

        # normalize coordinates to [-1, 1]
        sample_coords_norm = normalize_coords(sample_coords, h, w)  # [-1, 1]
        window_feature = F.grid_sample(feature1, sample_coords_norm,
                                       padding_mode=padding_mode, align_corners=True
                                       ).permute(0, 2, 1, 3)  # [B, N, C, (2R+1)^2]

        corr = torch.matmul(query, window_feature).squeeze(-2) / (c ** 0.5)  # [B, N, (2R+1)^2]
        corr = corr.masked_fill(~(valid_x & valid_y), -1e9 if corr.dtype == torch.float32 else float("-inf"))
        prob = F.softmax(corr, -1)  # [B, N, (2R+1)^2]
        correspondence.append(torch.matmul(prob.unsqueeze(-2), sample_coords).squeeze(-2))  # [B, N, 2]

    correspondence = torch.cat(correspondence, dim=1).view(b, h, w, 2).permute(0, 3, 1, 2)  # [B, 2, H, W]
    return correspondence - coords_init
