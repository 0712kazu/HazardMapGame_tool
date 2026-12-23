open(IN,"../mesh3.lst") || die "Can't open ../mesh3.lst\n";
my @mesh3;
while(<IN>){
	s/\s+$//;
	push(@mesh3,$_);
}
open(OUT,">tmp.aml") || die "Can't open tmp.aml\n";

print OUT "append pol10 poly\n ";
for (my $i = 0;$i<@mesh3;$i++){
	$line=sprintf("../m3_dir/%s/pol%s",$mesh3[$i],$mesh3[$i]);
	print OUT "$line\n";
}
print OUT "end\n";

print OUT "append pnt10 point\n";
for (my $i = 0;$i<@mesh3;$i++){
	$line=sprintf("../m3_dir/%s/pnt%s",$mesh3[$i],$mesh3[$i]);
	print OUT "$line\n";
}
print OUT "end\n";
