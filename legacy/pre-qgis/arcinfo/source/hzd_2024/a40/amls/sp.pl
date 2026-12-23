$ken=$ARGV[0];
open(IN,"tmp.lst") || die "Can't open tmp.lst\n";
open(OUT,">tmp.aml") || die "Can' open tmp.aml\n";
while(<IN>){
	s/\s+$//;
	print OUT "reselect mesh1 tmpc\n";
	print OUT "res mesh1 = $_\n";
	print OUT "[ unquote ]\n";
	print OUT "n\n";
	print OUT "n\n";
	print OUT "build tmpc\n";
    $line=sprintf("&if [ exists ../pref_dir/w%s/a40_%s -cov ] &then kill ../pref_dir/w%s/a40_%s all",$ken,$_,$ken,$_);
	print OUT "$line\n";
    $line=sprintf("clip ../pref_dir/w%s/a40 tmpc ../pref_dir/w%s/a40_%s poly 0.0000000001",$ken,$ken,$_);
	print OUT "$line\n";
	print OUT "kill tmpc all\n";
}
