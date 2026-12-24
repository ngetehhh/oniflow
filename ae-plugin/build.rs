use pipl::*;

fn main() {
    // A bug in the plug-in must not take After Effects down with it.
    println!("cargo:rustc-cfg=catch_panics");
    println!("cargo:rustc-check-cfg=cfg(catch_panics)");
    pipl::plugin_build(vec![
        Property::Kind(PIPLType::AEEffect),
        Property::Name("Oniflow Ramp"),
        Property::Category("Oniflow"),
        Property::CodeWin64X86("EffectMain"),
        Property::AE_PiPL_Version { major: 2, minor: 0 },
        Property::AE_Effect_Spec_Version { major: 13, minor: 28 },
        Property::AE_Effect_Version { version: 0, subversion: 1, bugversion: 0, stage: Stage::Develop, build: 1 },
        Property::AE_Effect_Info_Flags(0),
        // The result depends on Time Remap and on frames at other times.
        Property::AE_Effect_Global_OutFlags(
            OutFlags::NonParamVary | OutFlags::WideTimeInput | OutFlags::PixIndependent | OutFlags::DeepColorAware,
        ),
        Property::AE_Effect_Global_OutFlags_2(
            OutFlags2::FloatColorAware | OutFlags2::SupportsSmartRender
                | OutFlags2::AutomaticWideTimeInput | OutFlags2::IMixGuidDependencies
                | OutFlags2::SupportsThreadedRendering | OutFlags2::SupportsGetFlattenedSequenceData,
        ),
        Property::AE_Effect_Match_Name("ONIFLOW Ramp"),
        Property::AE_Reserved_Info(8),
        Property::AE_Effect_Support_URL("https://github.com/ngetehhh/oniflow"),
    ])
}
