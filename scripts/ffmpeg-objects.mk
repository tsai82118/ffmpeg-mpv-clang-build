# Loaded second, after FFmpeg's own Makefile. Exclude all executable targets.
.PHONY: ci-terminal-objects
ci-terminal-objects: $(filter %.a,$(FF_DEP_LIBS)) $(foreach tool,$(AVPROGS-yes),$(filter %.o,$(OBJS-$(tool))))
